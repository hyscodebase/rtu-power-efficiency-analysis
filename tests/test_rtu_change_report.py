from __future__ import annotations

import dataclasses
import hashlib
import json
import math
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import numpy as np
import pandas as pd

import rtu_change_report as report
import rtu_efficiency_analysis as analysis


PROJECT_ROOT = Path(__file__).resolve().parents[1]
RAW_MODULE_NAMES = ("PRIVATE-RTU-B", "PRIVATE-RTU-A")
TEST_CONFIG = dataclasses.replace(
    report.DEFAULT_CHANGE_REPORT_CONFIG,
    min_observed_days=1,
    min_coverage_ratio=1e-4,
)


def artifact_record(path: Path, *, include_rows: bool = True) -> dict[str, object]:
    payload = path.read_bytes()
    record: dict[str, object] = {
        "path": path.name,
        "bytes": len(payload),
        "sha256": hashlib.sha256(payload).hexdigest(),
    }
    if include_rows:
        lines = payload.count(b"\n")
        if payload and not payload.endswith(b"\n"):
            lines += 1
        record["rows"] = max(lines - 1, 0)
    return record


def _daily_row(
    module: str,
    date: str,
    *,
    rows: int,
    active_power: float,
    pf: float,
    risk: float,
    low_pf_rows: int = 0,
    low_voltage_rows: int = 0,
) -> dict[str, object]:
    return {
        report.MODULE_COL: module,
        "date": date,
        "rows": rows,
        "active_power_sum": active_power * rows,
        "pf_sum": pf * rows,
        "low_pf_rows": low_pf_rows,
        "low_voltage_rows": low_voltage_rows,
        "risk_mean": risk,
        "relative_excess_active_power_time_native_hours": 0.0,
        "active_power_mean": active_power,
        "pf_vi_weighted_pct": pf,
        "low_pf_exposure_pct": low_pf_rows / rows * 100,
        "low_voltage_exposure_pct": low_voltage_rows / rows * 100,
    }


def make_inputs() -> tuple[pd.DataFrame, pd.DataFrame]:
    a = "PRIVATE-RTU-A"
    b = "PRIVATE-RTU-B"
    daily_rows = [
        _daily_row(
            a,
            "2025-01-01",
            rows=100,
            active_power=10.0,
            pf=95.0,
            risk=0.1,
        ),
        _daily_row(
            a,
            "2025-01-02",
            rows=300,
            active_power=20.0,
            pf=93.0,
            risk=0.3,
        ),
        _daily_row(
            a,
            "2025-02-01",
            rows=200,
            active_power=30.0,
            pf=90.0,
            risk=0.4,
            low_pf_rows=20,
        ),
        _daily_row(
            a,
            "2025-02-02",
            rows=200,
            active_power=40.0,
            pf=88.0,
            risk=0.6,
            low_pf_rows=40,
        ),
        _daily_row(
            b,
            "2025-01-01",
            rows=100,
            active_power=50.0,
            pf=97.0,
            risk=0.2,
        ),
        _daily_row(
            b,
            "2025-01-02",
            rows=300,
            active_power=50.0,
            pf=97.0,
            risk=0.2,
        ),
        _daily_row(
            b,
            "2025-02-01",
            rows=200,
            active_power=50.0,
            pf=97.0,
            risk=0.2,
        ),
        _daily_row(
            b,
            "2025-02-02",
            rows=200,
            active_power=50.0,
            pf=97.0,
            risk=0.2,
        ),
    ]
    daily = pd.DataFrame(daily_rows).loc[:, list(report.DAILY_COLUMNS)]

    monthly_rows: list[dict[str, object]] = []
    for module, month, total, low_pf, low_voltage in (
        (a, "2025-01", 410, 20, 0),
        (a, "2025-02", 420, 100, 0),
        (b, "2025-01", 410, 0, 0),
        (b, "2025-02", 420, 0, 0),
    ):
        monthly_rows.append(
            {
                report.MODULE_COL: module,
                "month": month,
                "total_rows": total,
                "low_pf_rows": low_pf,
                "low_voltage_rows": low_voltage,
                "low_pf_exposure_pct": low_pf / total * 100,
                "low_voltage_exposure_pct": low_voltage / total * 100,
            }
        )
    monthly = pd.DataFrame(monthly_rows).loc[:, list(report.MONTHLY_COLUMNS)]
    return daily, monthly


def write_fixture(
    root: Path,
    *,
    output_name: str = "change_outputs",
) -> report.ChangeReportPaths:
    analysis_dir = root / "analysis"
    analysis_dir.mkdir(parents=True, exist_ok=True)
    daily_path = analysis_dir / report.DAILY_INPUT_NAME
    monthly_path = analysis_dir / report.MONTHLY_INPUT_NAME
    metadata_path = analysis_dir / report.ANALYSIS_METADATA_NAME
    daily, monthly = make_inputs()
    daily.to_csv(daily_path, index=False)
    monthly.to_csv(monthly_path, index=False)
    metadata = {
        "schema_version": analysis.ANALYSIS_SCHEMA_VERSION,
        "analysis_code_version": analysis.ANALYSIS_CODE_VERSION,
        "generator": {
            "path": Path(analysis.__file__).name,
            "sha256": hashlib.sha256(Path(analysis.__file__).read_bytes()).hexdigest(),
        },
        "scan_cache_fingerprint": "f" * 64,
        "analysis_config": analysis.DEFAULT_ANALYSIS_CONFIG.to_dict(),
        "unit_config": {
            "units_confirmed": False,
            "active_power_unit": "native",
            "accumulated_energy_unit": "native",
            "active_power_to_watts": None,
            "accumulated_energy_to_wh": None,
        },
        "source": {
            "file_name": "private_source.csv",
            "size_bytes": 123456,
            "sha256": "a" * 64,
        },
        "artifacts": {
            daily_path.name: artifact_record(daily_path),
            monthly_path.name: artifact_record(monthly_path),
        },
    }
    metadata_path.write_text(
        json.dumps(metadata, ensure_ascii=False, sort_keys=True, indent=2) + "\n",
        encoding="utf-8",
    )
    return report.ChangeReportPaths(
        analysis_metadata_path=metadata_path,
        daily_metrics_path=daily_path,
        monthly_exposure_path=monthly_path,
        output_dir=root / output_name,
    )


def fixed_provenance(
    change_input: report.ChangeReportInput,
    config: report.ChangeReportConfig = TEST_CONFIG,
) -> dict[str, object]:
    return {
        "schema_version": 1,
        "generated_at_utc": "2026-07-14T00:00:00Z",
        "git": {"available": False, "commit_sha": None, "dirty": None},
        "source": {
            "file_name": report.DAILY_INPUT_NAME,
            "size_bytes": change_input.daily_artifact["bytes"],
            "sha256": change_input.daily_artifact["sha256"],
        },
        "generator": report._expected_provenance_generator(),
        "analysis_parameters": config.to_dict(),
        "runtime": {
            "python": "fixture",
            "packages": {"numpy": np.__version__, "pandas": pd.__version__},
        },
    }


def analyze_fixture(
    paths: report.ChangeReportPaths,
    config: report.ChangeReportConfig = TEST_CONFIG,
) -> tuple[report.ChangeReportInput, report.ChangeReportResult]:
    change_input = report.load_change_report_input(paths, config)
    result = report.analyze_monthly_changes(
        change_input,
        config,
        provenance=fixed_provenance(change_input, config),
    )
    return change_input, result


def output_hashes(output_dir: Path) -> dict[str, str]:
    names = [filename for filename, _ in report.EXPORT_TABLES]
    names.append(report.CHANGE_REPORT_NAME)
    return {
        name: hashlib.sha256((output_dir / name).read_bytes()).hexdigest()
        for name in names
    }


class ChangeReportSyntheticTests(unittest.TestCase):
    def test_weighted_formulas_scope_coverage_and_screening(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            paths = write_fixture(Path(temp_dir))
            _, result = analyze_fixture(paths)

            monthly = result.monthly_equipment_diagnostics.set_index(
                ["equipment_alias", "month"]
            )
            january = monthly.loc[("EQ-01", "2025-01")]
            self.assertAlmostEqual(january["active_power_mean_native"], 17.5)
            self.assertAlmostEqual(january["pf_vi_weighted_pct"], 93.5)
            self.assertAlmostEqual(january["risk_mean"], 0.25)
            self.assertEqual(int(january["daily_valid_rows"]), 400)
            self.assertEqual(int(january["monthly_all_rows"]), 410)
            self.assertEqual(int(january["trailing_scope_rows"]), 10)
            self.assertAlmostEqual(
                january["low_pf_exposure_pct"], 20 / 410 * 100
            )
            expected_coverage = 400 / (31 * 17_280)
            self.assertAlmostEqual(january["coverage_ratio"], expected_coverage)
            self.assertAlmostEqual(
                january["daily_valid_coverage_ratio"], expected_coverage
            )
            self.assertGreater(
                january["date_coverage_ratio"], january["coverage_ratio"]
            )
            self.assertTrue(bool(january["eligible"]))
            self.assertFalse(bool(january["month_complete"]))

            changes = result.monthly_relative_changes.set_index(
                ["equipment_alias", "reference_month", "target_month", "metric"]
            )
            pf_change = changes.loc[
                ("EQ-01", "2025-01", "2025-02", "pf_vi_weighted_pct")
            ]
            self.assertAlmostEqual(pf_change["change_value"], -4.5)
            self.assertAlmostEqual(pf_change["robust_shift"], 5 / 1.4826)
            self.assertEqual(pf_change["screen_level"], "priority")
            exposure_change = changes.loc[
                ("EQ-01", "2025-01", "2025-02", "low_pf_exposure_pct")
            ]
            self.assertAlmostEqual(
                exposure_change["change_value"], 100 / 420 * 100 - 20 / 410 * 100
            )
            self.assertEqual(
                exposure_change["robust_shift_basis"],
                "daily_valid_exposure_corroboration",
            )
            self.assertAlmostEqual(exposure_change["robust_shift"], 150.0)
            self.assertEqual(exposure_change["screen_level"], "priority")
            latest = result.latest_equipment_review.set_index("equipment_alias")
            self.assertEqual(latest.loc["EQ-01", "screen_level"], "priority")
            self.assertTrue(bool(latest.loc["EQ-01", "provisional"]))
            self.assertEqual(len(result.monthly_relative_changes), 10)

    def test_nonconsecutive_months_fail_closed(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            paths = write_fixture(Path(temp_dir))
            change_input = report.load_change_report_input(paths, TEST_CONFIG)
            daily = change_input.daily.copy()
            monthly = change_input.monthly.copy()
            daily["date"] = daily["date"].str.replace(
                "2025-02", "2025-03", regex=False
            )
            monthly["month"] = monthly["month"].replace(
                {"2025-02": "2025-03"}
            )
            changed = dataclasses.replace(
                change_input,
                daily=daily,
                monthly=monthly,
            )
            with self.assertRaisesRegex(ValueError, "must be consecutive"):
                report.analyze_monthly_changes(
                    changed,
                    TEST_CONFIG,
                    provenance=fixed_provenance(change_input),
                )

    def test_output_privacy_storage_policy_and_determinism(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            paths = write_fixture(Path(temp_dir))
            report.run_change_report(paths, TEST_CONFIG)
            first_hashes = output_hashes(paths.output_dir)
            first_metadata = json.loads(paths.metadata_path.read_text(encoding="utf-8"))
            report.run_change_report(paths, TEST_CONFIG)
            second_hashes = output_hashes(paths.output_dir)
            second_metadata = json.loads(paths.metadata_path.read_text(encoding="utf-8"))
            self.assertEqual(first_hashes, second_hashes)
            self.assertEqual(
                first_metadata["change_report_fingerprint"],
                second_metadata["change_report_fingerprint"],
            )

            output_text = "\n".join(
                path.read_text(encoding="utf-8")
                for path in paths.output_dir.iterdir()
                if path.is_file() and path.name != report.CHANGE_REPORT_LOCK_NAME
            )
            for raw_name in RAW_MODULE_NAMES:
                self.assertNotIn(raw_name, output_text)
            self.assertIn("EQ-01", output_text)
            privacy = second_metadata["privacy"]
            self.assertFalse(privacy["anonymous_or_linkage_safe"])
            self.assertFalse(privacy["exports_raw_equipment_names"])
            self.assertTrue(privacy["repository_context_linkability"])
            self.assertFalse(privacy["public_release_safe"])
            self.assertFalse(privacy["output_directory_git_ignored"])
            self.assertTrue(privacy["output_directory_outside_repository"])

        default_policy = report._output_storage_policy(
            PROJECT_ROOT / "rtu_change_report_outputs"
        )
        self.assertTrue(default_policy["output_directory_git_ignored"])
        self.assertFalse(default_policy["output_directory_outside_repository"])
        unsafe = PROJECT_ROOT / "unignored-change-report-test-output"
        self.assertFalse(unsafe.exists())
        with self.assertRaisesRegex(ValueError, "must be covered by Git ignore"):
            report._output_storage_policy(unsafe)
        self.assertFalse(unsafe.exists())

    def test_input_artifact_and_raw_source_tampering_fail_closed(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            paths = write_fixture(Path(temp_dir))
            paths.daily_metrics_path.write_bytes(
                paths.daily_metrics_path.read_bytes() + b"\n"
            )
            with self.assertRaisesRegex(
                ValueError, "daily metrics differ from analysis metadata"
            ):
                report.load_change_report_input(paths, TEST_CONFIG)

        with tempfile.TemporaryDirectory() as temp_dir:
            paths = write_fixture(Path(temp_dir))
            metadata = json.loads(
                paths.analysis_metadata_path.read_text(encoding="utf-8")
            )
            metadata["source"]["file_name"] = "/private/telemetry.csv"
            paths.analysis_metadata_path.write_text(
                json.dumps(metadata), encoding="utf-8"
            )
            with self.assertRaisesRegex(ValueError, "safe basename"):
                report.load_change_report_input(paths, TEST_CONFIG)

    def test_mutated_result_and_stale_source_cannot_commit(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            paths = write_fixture(Path(temp_dir))
            _, result = analyze_fixture(paths)
            result.monthly_equipment_diagnostics.loc[
                0, "low_pf_exposure_pct"
            ] += 1.0
            with self.assertRaises(AssertionError):
                report.export_change_report(result, paths)
            self.assertFalse(paths.metadata_path.exists())

        with tempfile.TemporaryDirectory() as temp_dir:
            paths = write_fixture(Path(temp_dir))
            _, result = analyze_fixture(paths)
            paths.daily_metrics_path.write_bytes(
                paths.daily_metrics_path.read_bytes() + b"\n"
            )
            with self.assertRaisesRegex(RuntimeError, "daily metrics changed"):
                report.export_change_report(result, paths)
            self.assertFalse(paths.metadata_path.exists())

    def test_run_uses_shared_analysis_then_exclusive_output_locks(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            paths = write_fixture(Path(temp_dir))
            original_flock = report.fcntl.flock
            operations: list[int] = []

            def recording_flock(descriptor: int, operation: int) -> object:
                operations.append(operation)
                return original_flock(descriptor, operation)

            with mock.patch.object(
                report.fcntl,
                "flock",
                side_effect=recording_flock,
            ):
                report.run_change_report(paths, TEST_CONFIG)

            self.assertEqual(operations.count(report.fcntl.LOCK_SH), 2)
            self.assertEqual(operations.count(report.fcntl.LOCK_EX), 1)
            self.assertEqual(operations.count(report.fcntl.LOCK_UN), 3)
            second_shared = operations.index(
                report.fcntl.LOCK_SH,
                operations.index(report.fcntl.LOCK_SH) + 1,
            )
            exclusive = operations.index(report.fcntl.LOCK_EX)
            self.assertLess(second_shared, exclusive)

    def test_atomic_failure_removes_metadata_and_temporary_files(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            paths = write_fixture(Path(temp_dir))
            _, result = analyze_fixture(paths)
            with mock.patch.object(
                pd.DataFrame,
                "to_csv",
                side_effect=RuntimeError("synthetic serialization failure"),
            ):
                with self.assertRaisesRegex(RuntimeError, "serialization failure"):
                    report._atomic_write_csv(
                        result.monthly_equipment_diagnostics,
                        paths.output_dir / "probe.csv",
                    )
            self.assertFalse(paths.output_dir.exists())

            report.run_change_report(paths, TEST_CONFIG)
            self.assertTrue(paths.metadata_path.is_file())
            _, fresh_result = analyze_fixture(paths)
            original_write = report._atomic_write_csv
            calls = 0

            def fail_second(
                frame: pd.DataFrame,
                destination: Path,
            ) -> dict[str, object]:
                nonlocal calls
                calls += 1
                if calls == 1:
                    return original_write(frame, destination)
                raise RuntimeError("synthetic table export failure")

            with mock.patch.object(
                report,
                "_atomic_write_csv",
                side_effect=fail_second,
            ):
                with self.assertRaisesRegex(RuntimeError, "table export failure"):
                    report.export_change_report(fresh_result, paths)
            self.assertEqual(calls, 2)
            self.assertFalse(paths.metadata_path.exists())
            self.assertEqual(
                [path.name for path in paths.output_dir.glob("*.tmp")],
                [],
            )
            self.assertTrue(
                (paths.output_dir / report.CHANGE_REPORT_LOCK_NAME).is_file()
            )

    def test_cli_emits_one_identifier_free_json_line_with_api_parity(self) -> None:
        env = os.environ.copy()
        env["PYTHONPATH"] = os.pathsep.join(
            filter(None, (str(PROJECT_ROOT), env.get("PYTHONPATH")))
        )
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            cli_paths = write_fixture(root, output_name="cli_outputs")
            command = [
                sys.executable,
                "-m",
                "rtu_change_report",
                "--analysis-metadata-path",
                str(cli_paths.analysis_metadata_path),
                "--daily-metrics-path",
                str(cli_paths.daily_metrics_path),
                "--monthly-exposure-path",
                str(cli_paths.monthly_exposure_path),
                "--output-dir",
                str(cli_paths.output_dir),
            ]
            completed = subprocess.run(
                command,
                cwd=PROJECT_ROOT,
                env=env,
                check=False,
                capture_output=True,
                text=True,
            )
            self.assertEqual(completed.returncode, 0, completed.stderr)
            lines = completed.stdout.strip().splitlines()
            self.assertEqual(len(lines), 1)
            payload = json.loads(lines[0])
            self.assertEqual(
                payload,
                {
                    "artifacts": 4,
                    "change_report_code_version": report.CHANGE_REPORT_CODE_VERSION,
                    "change_report_schema_version": report.CHANGE_REPORT_SCHEMA_VERSION,
                    "equipment_aliases": 2,
                    "input_daily_rows": 8,
                    "input_monthly_rows": 4,
                    "latest_review_rows": 2,
                    "monthly_rows": 4,
                    "relative_change_rows": 10,
                },
            )
            streams = completed.stdout + completed.stderr
            self.assertNotIn(str(root.resolve()), streams)
            for raw_name in RAW_MODULE_NAMES:
                self.assertNotIn(raw_name, streams)

            api_paths = report.ChangeReportPaths(
                analysis_metadata_path=cli_paths.analysis_metadata_path,
                daily_metrics_path=cli_paths.daily_metrics_path,
                monthly_exposure_path=cli_paths.monthly_exposure_path,
                output_dir=root / "api_outputs",
            )
            api_result = report.run_change_report(api_paths)
            self.assertEqual(payload["monthly_rows"], len(api_result.monthly_equipment_diagnostics))
            self.assertEqual(
                output_hashes(cli_paths.output_dir), output_hashes(api_paths.output_dir)
            )


if __name__ == "__main__":
    unittest.main()
