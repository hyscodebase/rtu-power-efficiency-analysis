from __future__ import annotations

import dataclasses
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import numpy as np
import pandas as pd

import rtu_efficiency_analysis as analysis
from rtu_efficiency import ANOMALY_COLUMNS
from rtu_efficiency_scan import (
    DEFAULT_SCAN_CONFIG,
    MODULE_COL,
    ScanPaths,
    ScanResult,
    load_or_scan,
)
from tests.test_rtu_efficiency_scan import RAW_MODULE_NAMES, write_tiny_rtu_csv
from rtu_units import UnitConfig


PROJECT_ROOT = Path(__file__).resolve().parents[1]


def artifact_record(path: Path) -> dict[str, object]:
    payload = path.read_bytes()
    line_count = payload.count(b"\n")
    if payload and not payload.endswith(b"\n"):
        line_count += 1
    return {
        "path": path.name,
        "rows": max(line_count - 1, 0),
        "bytes": len(payload),
        "sha256": hashlib.sha256(payload).hexdigest(),
    }


def make_windows() -> pd.DataFrame:
    records: list[dict[str, object]] = []
    start = pd.Timestamp("2025-01-01 00:00:00")
    for module_index, module in enumerate(("RTU-A", "RTU-B")):
        for offset in range(4):
            rows = 180
            active_power = float(100 + 20 * module_index + 5 * offset)
            pf = float(96 - module_index - offset)
            low_pf_rows = 12 if offset == 3 else 0
            low_voltage_rows = 6 if module_index == 1 and offset >= 2 else 0
            current_unbalance = float(1 + module_index + offset / 10)
            voltage_unbalance = float(0.5 + offset / 20)
            i2_loss = float(0.2 + offset / 100)
            reactive_ratio = float(0.1 + offset / 100)
            window_start = start + pd.Timedelta(
                hours=module_index, minutes=15 * offset
            )
            records.append(
                {
                    MODULE_COL: module,
                    "bucket_code": int(window_start.strftime("%Y%m%d%H%M")),
                    "rows": rows,
                    "window_start": window_start,
                    "coverage": 1.0,
                    "duration_hours": rows * 5 / 3600,
                    "active_power_mean": active_power,
                    "active_power_sum": active_power * rows,
                    "pf_vi_weighted_pct": pf,
                    "pf_vi_weighted_sum": pf * rows,
                    "pf_pq_pct": pf - 0.5,
                    "pf_pq_sum": (pf - 0.5) * rows,
                    "reactive_ratio": reactive_ratio,
                    "current_unbalance_pct": current_unbalance,
                    "current_unbalance_sum": current_unbalance * rows,
                    "line_voltage_unbalance_pct": voltage_unbalance,
                    "line_voltage_unbalance_sum": voltage_unbalance * rows,
                    "i2_loss_proxy_pct": i2_loss,
                    "i2_loss_proxy_sum": i2_loss * rows,
                    "mean_phase_voltage": 230.0 - module_index,
                    "low_pf_count": low_pf_rows,
                    "low_voltage_count": low_voltage_rows,
                    "severe_voltage_count": 0,
                    "low_pf_exposure_pct": low_pf_rows / rows * 100,
                    "low_voltage_exposure_pct": low_voltage_rows / rows * 100,
                }
            )
    return pd.DataFrame(records)


def make_sample() -> pd.DataFrame:
    records: list[dict[str, float | str | pd.Timestamp]] = []
    for index, power in enumerate((90.0, 100.0, 115.0, 130.0)):
        records.append(
            {
                MODULE_COL: "RTU-A" if index < 2 else "RTU-B",
                "local_datetime": pd.Timestamp("2025-01-01")
                + pd.Timedelta(seconds=5 * index),
                "activePower": power,
                "reactivePowerLagging": 20.0 + index,
                "voltageR": 230.0,
                "voltageS": 231.0,
                "voltageT": 229.0,
                "currentR": 1.0 + index / 10,
                "currentS": 1.1 + index / 10,
                "currentT": 0.9 + index / 10,
                "mean_phase_voltage": 230.0,
                "mean_current": 1.0 + index / 10,
                "pf_vi_weighted_pct": 95.0 - index,
                "pf_pq_pct": 94.5 - index,
                "pf_gap_pct_point": 0.5,
                "current_unbalance_pct": 10.0,
                "line_voltage_unbalance_pct": 0.5,
                "i2_loss_proxy_pct": 0.3,
                "power_to_mean_vi_ratio": power / 230.0,
            }
        )
    return pd.DataFrame(records)


def empty_anomalies() -> pd.DataFrame:
    return pd.DataFrame(columns=ANOMALY_COLUMNS)


def make_metadata(
    windows: pd.DataFrame,
    artifact_records: dict[str, dict[str, object]],
) -> dict[str, object]:
    module_counts = {
        str(module): int(group["rows"].sum())
        for module, group in windows.groupby(MODULE_COL, observed=True)
    }
    rows = int(sum(module_counts.values()))
    thresholds = DEFAULT_SCAN_CONFIG.thresholds.to_dict()
    per_module_intervals = {
        module: count - 1 for module, count in module_counts.items()
    }
    return {
        "cache_fingerprint": "f" * 64,
        "provenance": {
            "schema_version": 1,
            "generated_at_utc": "2026-07-14T00:00:00Z",
            "git": {"available": False, "commit_sha": None, "dirty": None},
            "source": {
                "file_name": "fixture.csv",
                "size_bytes": 0,
                "sha256": "0" * 64,
            },
            "generator": {
                "version": "fixture",
                "code_sha256": "1" * 64,
                "files": [],
            },
            "analysis_parameters": {},
            "runtime": {"python": "fixture", "packages": {}},
        },
        "cache_manifest": {
            "analysis_config": {
                "window_minutes": DEFAULT_SCAN_CONFIG.window_minutes,
                "expected_interval_seconds": (
                    DEFAULT_SCAN_CONFIG.expected_interval_seconds
                ),
                "min_window_coverage": DEFAULT_SCAN_CONFIG.min_window_coverage,
                "thresholds": thresholds,
            }
        },
        "window_minutes": DEFAULT_SCAN_CONFIG.window_minutes,
        "expected_interval_seconds": DEFAULT_SCAN_CONFIG.expected_interval_seconds,
        "rows": rows,
        "module_counts": module_counts,
        "operation_counts": {"1": rows},
        "missing_counts": {"activePower": 0, "localtime": 0},
        "quality_counts": {"timestamp_non_increasing_steps": 0},
        "timestamp_duplicate_key_excess_estimate": 0,
        "timestamp_duplicate_rows_in_groups_estimate": 0,
        "row_anomaly_rows": 0,
        "row_anomaly_cache": {
            "matched_rows": 0,
            "cached_rows": 0,
            "dropped_rows": 0,
            "max_rows": 100,
            "peak_buffer_rows": 0,
            "truncated": False,
        },
        "cache_artifacts": artifact_records,
        "power_integration": {
            "axis": "localtime",
            "method": "left_rectangle",
            "cadence_policy": "exact_only",
            "expected_interval_seconds": (
                DEFAULT_SCAN_CONFIG.expected_interval_seconds
            ),
            "valid_intervals": rows - len(module_counts),
            "excluded_intervals": 0,
        },
        "module_energy": {
            module: {
                "rows": count,
                "counter_energy_native_delta": 1.0,
                "integrated_active_power_native_hours": 1.0,
                "integrated_interval_count": per_module_intervals[module],
                "excluded_interval_count": 0,
            }
            for module, count in module_counts.items()
        },
    }


def make_scan_result(root: Path) -> ScanResult:
    root.mkdir(parents=True, exist_ok=True)
    artifact_paths: dict[str, Path] = {}
    artifact_records: dict[str, dict[str, object]] = {}
    for key in ("window", "sample", "anomaly", "timestamp"):
        path = root / f"{key}.csv"
        path.write_text("value\n", encoding="utf-8")
        artifact_paths[key] = path
        artifact_records[key] = artifact_record(path)

    windows = make_windows()
    metadata = make_metadata(windows, artifact_records)
    valid_windows = (
        windows.loc[
            windows["coverage"] >= DEFAULT_SCAN_CONFIG.min_window_coverage
        ]
        .sort_values([MODULE_COL, "window_start"])
        .reset_index(drop=True)
    )
    return ScanResult(
        windows=windows,
        valid_windows=valid_windows,
        sample=make_sample(),
        anomalies=empty_anomalies(),
        timestamp_anomalies=pd.DataFrame(
            columns=[
                MODULE_COL,
                "localtime",
                "previous_timestamp",
                "timestamp",
                "diff_ms",
            ]
        ),
        metadata=metadata,
        data_source="scan",
        artifact_paths=artifact_paths,
    )


def make_run_rows() -> pd.DataFrame:
    rows: list[dict[str, object]] = []
    base = pd.Timestamp("2025-01-01 00:00:00")
    for module, offsets in (("RTU-A", (0, 5, 15)), ("RTU-B", (5, 10))):
        for offset in offsets:
            rows.append(
                {
                    MODULE_COL: module,
                    "local_datetime": base + pd.Timedelta(seconds=offset),
                    "activePower": 100.0,
                    "pf_mean_pct": 80.0,
                    "mean_phase_voltage": 230.0,
                    "low_pf_flag": True,
                    "low_mean_voltage_flag": False,
                    "severe_phase_voltage_flag": False,
                }
            )
    return pd.DataFrame(rows)


class EfficiencyAnalysisModuleTests(unittest.TestCase):
    def test_import_is_quiet_has_no_side_effects_or_ui_dependencies(self) -> None:
        source = (PROJECT_ROOT / "rtu_efficiency_analysis.py").read_text(
            encoding="utf-8"
        )
        for forbidden_import in (
            "IPython",
            "Jupyter",
            "matplotlib",
            "seaborn",
        ):
            self.assertIsNone(
                re.search(
                    rf"^\s*(?:from|import)\s+{re.escape(forbidden_import)}\b",
                    source,
                    flags=re.MULTILINE,
                )
            )
        self.assertNotIn("get_ipython(", source)

        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            env = os.environ.copy()
            env["PYTHONPATH"] = os.pathsep.join(
                filter(None, (str(PROJECT_ROOT), env.get("PYTHONPATH")))
            )
            completed = subprocess.run(
                [sys.executable, "-c", "import rtu_efficiency_analysis"],
                cwd=root,
                env=env,
                check=False,
                capture_output=True,
                text=True,
            )
            self.assertEqual(completed.returncode, 0, completed.stderr)
            self.assertEqual(completed.stdout, "")
            self.assertEqual(completed.stderr, "")
            self.assertEqual(list(root.iterdir()), [])

    def test_scoring_is_finite_for_single_and_constant_groups(self) -> None:
        windows = make_windows().iloc[:2].copy()
        for column in (
            "active_power_mean",
            "pf_vi_weighted_pct",
            "reactive_ratio",
            "current_unbalance_pct",
            "line_voltage_unbalance_pct",
            "i2_loss_proxy_pct",
        ):
            windows[column] = windows[column].iloc[0]
        windows["low_pf_exposure_pct"] = 0.0
        windows["low_voltage_exposure_pct"] = 0.0

        for frame in (windows.iloc[:1], windows):
            scored, _, _, p95, p99, *_ = analysis.score_valid_windows(
                frame, UnitConfig()
            )
            self.assertTrue(np.isfinite(scored["diagnostic_risk_score"]).all())
            self.assertTrue(np.isfinite(scored.filter(like="_scale")).all().all())
            self.assertTrue((scored.filter(like="_scale") > 0).all().all())
            self.assertTrue(np.isfinite(p95))
            self.assertTrue(np.isfinite(p99))
            self.assertEqual(scored["load_decile"].astype(int).min(), 0)

    def test_analysis_config_rejects_ambiguous_or_nonfinite_weights(self) -> None:
        canonical = analysis.DEFAULT_COMPONENT_WEIGHTS
        duplicate = canonical[:-1] + ((canonical[0][0], canonical[-1][1]),)
        unknown = canonical[:-1] + (("unknown_component", canonical[-1][1]),)
        negative = list(canonical)
        negative[0] = (negative[0][0], -0.1)
        negative[1] = (negative[1][0], negative[1][1] + 0.3)
        nonfinite = list(canonical)
        nonfinite[0] = (nonfinite[0][0], float("nan"))

        for weights, message in (
            (duplicate, "unique"),
            (unknown, "canonical"),
            (tuple(negative), "non-negative"),
            (tuple(nonfinite), "finite"),
        ):
            with self.subTest(message=message):
                with self.assertRaisesRegex(ValueError, message):
                    analysis.AnalysisConfig(component_weights=weights)

        for clip_min, clip_max in (
            (float("nan"), 6.0),
            (0.0, float("inf")),
        ):
            with self.assertRaisesRegex(ValueError, "clip bounds must be finite"):
                analysis.AnalysisConfig(
                    component_clip_min=clip_min,
                    component_clip_max=clip_max,
                )

    def test_native_and_confirmed_modes_gate_si_columns(self) -> None:
        windows = make_windows()
        metadata = make_metadata(windows, {})
        native_summary, native_energy, native_columns = (
            analysis.build_module_diagnostic_summary(
                windows, metadata, UnitConfig()
            )
        )
        confirmed_summary, confirmed_energy, confirmed_columns = (
            analysis.build_module_diagnostic_summary(
                windows, metadata, UnitConfig.confirmed_w_wh()
            )
        )
        self.assertIn("counter_energy_native_delta", native_columns)
        self.assertNotIn("relative_error_pct", native_summary.columns)
        self.assertNotIn("counter_energy_wh", native_energy.columns)
        self.assertEqual(
            confirmed_columns,
            ("counter_energy_kwh", "integrated_energy_kwh", "relative_error_pct"),
        )
        self.assertIn("relative_error_pct", confirmed_summary.columns)
        self.assertTrue((confirmed_energy["relative_error_pct"] == 0).all())

        native_scored = analysis.score_valid_windows(
            windows, UnitConfig()
        )
        confirmed_scored = analysis.score_valid_windows(
            windows, UnitConfig.confirmed_w_wh()
        )
        self.assertEqual(
            native_scored[7],
            "relative_excess_active_power_time_native_hours",
        )
        self.assertNotIn("relative_excess_energy_wh", native_scored[0].columns)
        self.assertEqual(confirmed_scored[7], "relative_excess_energy_wh")
        self.assertIn("expected_power_w", confirmed_scored[0].columns)
        self.assertIn("relative_excess_power_w", confirmed_scored[0].columns)
        self.assertIn("relative_excess_energy_wh", confirmed_scored[0].columns)

    def test_zero_and_truncated_row_cache_do_not_change_monthly_counts(self) -> None:
        windows = make_windows()
        zero_runs, zero_summary = analysis.build_anomaly_run_tables(
            empty_anomalies(),
            {"matched_rows": 0, "cached_rows": 0, "truncated": False},
            expected_interval_seconds=5,
        )
        self.assertTrue(zero_runs.empty)
        self.assertTrue(zero_summary.empty)
        self.assertEqual(tuple(zero_runs.columns), analysis.ANOMALY_RUN_COLUMNS)
        self.assertEqual(
            tuple(zero_summary.columns), analysis.ANOMALY_RUN_SUMMARY_COLUMNS
        )

        cached = make_run_rows().iloc[:2].copy()
        _, truncated_summary = analysis.build_anomaly_run_tables(
            cached,
            {"matched_rows": 100, "cached_rows": 2, "truncated": True},
            expected_interval_seconds=5,
        )
        monthly = analysis.build_monthly_anomaly_exposure(windows)
        self.assertFalse(truncated_summary.empty)
        self.assertTrue(truncated_summary["source_truncated"].all())
        self.assertTrue((truncated_summary["source_matched_rows"] == 100).all())
        self.assertTrue((truncated_summary["source_cached_rows"] == 2).all())
        self.assertGreater(int(monthly["low_pf_rows"].sum()), len(cached))
        self.assertEqual(int(monthly["total_rows"].sum()), int(windows["rows"].sum()))

    def test_anomaly_runs_require_exact_cadence_and_never_cross_modules(self) -> None:
        runs = analysis.extract_anomaly_runs(
            make_run_rows(),
            "low_pf_flag",
            "low_pf",
            expected_interval_seconds=5,
        )
        a_rows = sorted(
            runs.loc[runs[MODULE_COL] == "RTU-A", "rows"].astype(int).tolist()
        )
        b_rows = runs.loc[
            runs[MODULE_COL] == "RTU-B", "rows"
        ].astype(int).tolist()
        self.assertEqual(a_rows, [1, 2])
        self.assertEqual(b_rows, [2])
        self.assertTrue(
            (
                runs["duration_seconds"].astype(int)
                == runs["rows"].astype(int) * 5
            ).all()
        )

    def test_persistent_episodes_require_exact_adjacency_and_minimum_length(self) -> None:
        base = pd.Timestamp("2025-01-01")
        scored = pd.DataFrame(
            {
                MODULE_COL: ["RTU-A"] * 4 + ["RTU-B"],
                "window_start": [
                    base,
                    base + pd.Timedelta(minutes=15),
                    base + pd.Timedelta(minutes=45),
                    base + pd.Timedelta(minutes=60),
                    base,
                ],
                "watch_flag": [True] * 5,
                "diagnostic_risk_score": [3.0, 4.0, 2.0, 5.0, 9.0],
                "relative_excess": [1.0] * 5,
                "pf_vi_weighted_pct": [90.0] * 5,
                "low_pf_exposure_pct": [1.0] * 5,
                "low_voltage_exposure_pct": [0.0] * 5,
            }
        )
        episodes = analysis.build_persistent_episodes(
            scored,
            window_minutes=15,
            relative_excess_display_col="relative_excess",
        )
        self.assertEqual(len(episodes), 2)
        self.assertEqual(set(episodes[MODULE_COL]), {"RTU-A"})
        self.assertEqual(episodes["windows"].astype(int).tolist(), [2, 2])
        self.assertTrue((episodes["duration_minutes"] == 30).all())

    def test_daily_trends_keep_schema_when_no_day_is_complete(self) -> None:
        scored = make_windows().iloc[:1].copy()
        scored["diagnostic_risk_score"] = 0.0
        scored["relative_excess"] = 0.0
        daily, complete, trend, fleet = analysis.build_daily_trends(
            scored,
            expected_interval_seconds=5,
            min_window_coverage=0.8,
            relative_excess_display_col="relative_excess",
        )
        self.assertEqual(len(daily), 1)
        self.assertTrue(complete.empty)
        self.assertTrue(trend.empty)
        self.assertTrue(fleet.empty)
        self.assertIn("active_power_change_pct", trend.columns)
        self.assertIn("pf_median", fleet.columns)

    def test_scan_contract_and_validation_fail_closed(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            scan_result = make_scan_result(Path(temp_dir))
            mismatched_scan_config = dataclasses.replace(
                DEFAULT_SCAN_CONFIG, window_minutes=5
            )
            mismatched_analysis = analysis.AnalysisConfig.from_scan_config(
                mismatched_scan_config
            )
            with self.assertRaisesRegex(ValueError, "does not match"):
                analysis.analyze_scan_result(
                    scan_result, UnitConfig(), mismatched_analysis
                )

            bad_valid = dataclasses.replace(
                scan_result,
                valid_windows=scan_result.valid_windows.iloc[:-1].copy(),
            )
            with self.assertRaisesRegex(ValueError, "valid_windows"):
                analysis.analyze_scan_result(bad_valid, UnitConfig())

            bad_sample = dataclasses.replace(
                scan_result,
                sample=scan_result.sample.drop(columns=["pf_gap_pct_point"]),
            )
            with self.assertRaisesRegex(ValueError, "sample is missing columns"):
                analysis.analyze_scan_result(bad_sample, UnitConfig())

            result = analysis.analyze_scan_result(scan_result, UnitConfig())
            analysis.validate_analysis(scan_result, result, UnitConfig())
            with self.assertRaisesRegex(ValueError, "unit_config"):
                analysis.validate_analysis(
                    scan_result, result, UnitConfig.confirmed_w_wh()
                )

    def test_atomic_export_commits_exactly_eleven_tables_and_metadata_last(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            scan_result = make_scan_result(root / "scan")
            result = analysis.analyze_scan_result(scan_result, UnitConfig())
            output_dir = root / "analysis"
            original_write_json = analysis._atomic_write_json

            def assert_tables_then_write(payload: object, destination: Path) -> None:
                self.assertEqual(
                    {path.name for path in output_dir.glob("*.csv")},
                    {name for name, _ in analysis.EXPORT_TABLE_FIELDS},
                )
                original_write_json(payload, destination)

            with mock.patch.object(
                analysis,
                "_atomic_write_json",
                side_effect=assert_tables_then_write,
            ):
                records = analysis.export_analysis_tables(result, output_dir)

            self.assertEqual(tuple(records), tuple(result.export_tables()))
            self.assertEqual(len(records), 11)
            for filename, record in records.items():
                self.assertEqual(record, artifact_record(output_dir / filename))
            metadata_path = output_dir / analysis.ANALYSIS_METADATA_NAME
            metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
            self.assertEqual(metadata["artifacts"], records)
            self.assertEqual(
                metadata["scan_cache_fingerprint"], result.scan_fingerprint
            )
            self.assertRegex(metadata["generated_at_utc"], r"Z$")
            self.assertEqual(metadata["source"], result.scan_provenance["source"])
            self.assertEqual(metadata["scan_provenance"], dict(result.scan_provenance))
            self.assertIn("python", metadata["runtime"])
            self.assertEqual(
                set(metadata["runtime"]["packages"]), {"numpy", "pandas"}
            )
            self.assertEqual(
                set(metadata["git"]), {"available", "commit_sha", "dirty"}
            )

    def test_failed_atomic_export_removes_temporary_file(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            scan_result = make_scan_result(root / "scan")
            result = analysis.analyze_scan_result(scan_result, UnitConfig())
            output_dir = root / "analysis"

            def write_partial_then_fail(destination: object, *args: object, **kwargs: object) -> None:
                Path(destination).write_bytes(b"partial")
                raise RuntimeError("synthetic write failure")

            with mock.patch.object(
                pd.DataFrame,
                "to_csv",
                side_effect=write_partial_then_fail,
            ):
                with self.assertRaisesRegex(RuntimeError, "synthetic write failure"):
                    analysis.export_analysis_tables(result, output_dir)

            self.assertEqual(
                [path.name for path in output_dir.iterdir() if path.suffix == ".tmp"],
                [],
            )
            self.assertFalse((output_dir / "anomaly_runs.csv").exists())
            self.assertFalse(
                (output_dir / analysis.ANALYSIS_METADATA_NAME).exists()
            )

    def test_cli_scan_cache_and_api_outputs_have_private_parity(self) -> None:
        env = os.environ.copy()
        env["PYTHONPATH"] = os.pathsep.join(
            filter(None, (str(PROJECT_ROOT), env.get("PYTHONPATH")))
        )
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            data_path = root / "tiny.csv"
            output_dir = root / "outputs"
            write_tiny_rtu_csv(data_path)
            command = [
                sys.executable,
                "-m",
                "rtu_efficiency_analysis",
                "--data-path",
                str(data_path),
                "--output-dir",
                str(output_dir),
            ]

            first = subprocess.run(
                command,
                cwd=PROJECT_ROOT,
                env=env,
                check=False,
                capture_output=True,
                text=True,
            )
            self.assertEqual(first.returncode, 0, first.stderr)
            first_table_hashes = {
                filename: hashlib.sha256((output_dir / filename).read_bytes()).hexdigest()
                for filename, _ in analysis.EXPORT_TABLE_FIELDS
            }
            second = subprocess.run(
                command,
                cwd=PROJECT_ROOT,
                env=env,
                check=False,
                capture_output=True,
                text=True,
            )
            self.assertEqual(second.returncode, 0, second.stderr)
            second_table_hashes = {
                filename: hashlib.sha256((output_dir / filename).read_bytes()).hexdigest()
                for filename, _ in analysis.EXPORT_TABLE_FIELDS
            }
            self.assertEqual(first_table_hashes, second_table_hashes)
            first_payload = json.loads(first.stdout)
            second_payload = json.loads(second.stdout)
            self.assertEqual(first_payload["data_source"], "scan")
            self.assertEqual(second_payload["data_source"], "cache")
            self.assertEqual(
                {key: value for key, value in first_payload.items() if key != "data_source"},
                {key: value for key, value in second_payload.items() if key != "data_source"},
            )

            for completed, payload in (
                (first, first_payload),
                (second, second_payload),
            ):
                serialized = json.dumps(payload, ensure_ascii=False, sort_keys=True)
                self.assertNotIn(str(root.resolve()), serialized)
                self.assertNotIn(str(root.resolve()), completed.stderr)
                for module in RAW_MODULE_NAMES:
                    self.assertNotIn(module, serialized)
                    self.assertNotIn(module, completed.stderr)
                self.assertEqual(payload["analysis_tables"], 11)
                self.assertEqual(payload["rows"], 24)
                self.assertEqual(payload["windows"], 2)
                self.assertEqual(payload["valid_windows"], 0)

            scan_result = load_or_scan(
                ScanPaths(data_path=data_path, output_dir=output_dir),
                config=DEFAULT_SCAN_CONFIG,
                progress=None,
            )
            api_result = analysis.analyze_scan_result(
                scan_result,
                UnitConfig(),
                config=analysis.DEFAULT_ANALYSIS_CONFIG,
            )
            analysis.validate_analysis(scan_result, api_result, UnitConfig())
            self.assertEqual(scan_result.data_source, "cache")
            self.assertEqual(second_payload["rows"], scan_result.metadata["rows"])
            self.assertEqual(second_payload["windows"], len(scan_result.windows))
            self.assertEqual(
                second_payload["valid_windows"], len(scan_result.valid_windows)
            )
            self.assertEqual(
                second_payload["scan_cache_fingerprint"],
                api_result.scan_fingerprint,
            )
            self.assertEqual(
                second_payload["analysis_table_rows"],
                sum(len(frame) for frame in api_result.export_tables().values()),
            )

            metadata_path = output_dir / analysis.ANALYSIS_METADATA_NAME
            metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
            expected_names = set(api_result.export_tables())
            self.assertEqual(set(metadata["artifacts"]), expected_names)
            self.assertEqual(len(expected_names), 11)
            for filename, frame in api_result.export_tables().items():
                output_path = output_dir / filename
                self.assertTrue(output_path.is_file())
                self.assertEqual(
                    metadata["artifacts"][filename], artifact_record(output_path)
                )
                self.assertEqual(
                    metadata["artifacts"][filename]["rows"], len(frame)
                )
                self.assertEqual(
                    pd.read_csv(output_path, nrows=0).columns.tolist(),
                    frame.columns.tolist(),
                )
            self.assertTrue((output_dir / analysis.ANALYSIS_LOCK_NAME).is_file())
            self.assertEqual(
                [path for path in output_dir.iterdir() if path.suffix == ".tmp"],
                [],
            )

    def test_failed_reexport_removes_prior_marker_and_partial_temp(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            scan_result = make_scan_result(root / "scan")
            result = analysis.analyze_scan_result(scan_result, UnitConfig())
            output_dir = root / "analysis"
            analysis.export_analysis_tables(result, output_dir)
            metadata_path = output_dir / analysis.ANALYSIS_METADATA_NAME
            self.assertTrue(metadata_path.is_file())
            prior_metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
            self.assertEqual(len(prior_metadata["artifacts"]), 11)

            original_atomic_write_csv = analysis._atomic_write_csv
            calls = 0

            def fail_during_second_table(
                frame: pd.DataFrame, destination: Path
            ) -> dict[str, object]:
                nonlocal calls
                calls += 1
                if calls == 1:
                    return original_atomic_write_csv(frame, destination)

                def write_partial_then_fail(
                    temporary: object, *args: object, **kwargs: object
                ) -> None:
                    Path(temporary).write_bytes(b"partial second table")
                    raise RuntimeError("synthetic second-table failure")

                with mock.patch.object(
                    pd.DataFrame,
                    "to_csv",
                    side_effect=write_partial_then_fail,
                ):
                    return original_atomic_write_csv(frame, destination)

            with mock.patch.object(
                analysis,
                "_atomic_write_csv",
                side_effect=fail_during_second_table,
            ):
                with self.assertRaisesRegex(
                    RuntimeError, "synthetic second-table failure"
                ):
                    analysis.export_analysis_tables(result, output_dir)

            self.assertGreaterEqual(calls, 2)
            self.assertTrue((output_dir / analysis.EXPORT_TABLE_FIELDS[0][0]).is_file())
            self.assertFalse(metadata_path.exists())
            self.assertEqual(
                [path for path in output_dir.iterdir() if path.suffix == ".tmp"],
                [],
            )
            self.assertTrue((output_dir / analysis.ANALYSIS_LOCK_NAME).is_file())

    def test_cli_requires_both_source_and_output_paths(self) -> None:
        env = os.environ.copy()
        env["PYTHONPATH"] = os.pathsep.join(
            filter(None, (str(PROJECT_ROOT), env.get("PYTHONPATH")))
        )
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            output_dir = root / "outputs"
            completed = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "rtu_efficiency_analysis",
                    "--output-dir",
                    str(output_dir),
                ],
                cwd=PROJECT_ROOT,
                env=env,
                check=False,
                capture_output=True,
                text=True,
            )
            self.assertNotEqual(completed.returncode, 0)
            self.assertIn("--data-path", completed.stderr)
            self.assertIn("required", completed.stderr.lower())
            self.assertFalse(output_dir.exists())


if __name__ == "__main__":
    unittest.main()
