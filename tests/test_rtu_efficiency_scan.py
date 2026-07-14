from __future__ import annotations

import dataclasses
import json
import os
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pandas as pd


PROJECT_ROOT = Path(__file__).resolve().parents[1]
MODULE_COL = "module(equipment)"
RAW_MODULE_NAMES = ("SECRET-RTU-A", "SECRET-RTU-B")
REQUIRED_COLUMNS = [
    MODULE_COL,
    "timestamp",
    "localtime",
    "operation",
    "voltageR",
    "voltageS",
    "voltageT",
    "voltageRS",
    "voltageST",
    "voltageTR",
    "currentR",
    "currentS",
    "currentT",
    "activePower",
    "powerFactorR",
    "powerFactorS",
    "powerFactorT",
    "reactivePowerLagging",
    "accumActiveEnergy",
]


def write_tiny_rtu_csv(
    path: Path,
    *,
    anomaly_mode: str = "mixed",
    timestamp_rollback: bool = True,
) -> None:
    """Write two complete one-minute, five-second module streams."""

    if anomaly_mode not in {"mixed", "all", "none"}:
        raise ValueError(f"unsupported anomaly mode: {anomaly_mode}")

    start = datetime(2025, 3, 9, 2, 59, 0)
    base_timestamp_ms = 1_741_507_200_000
    records: list[dict[str, object]] = []
    for module_index, module in enumerate(RAW_MODULE_NAMES):
        for offset in range(12):
            local_datetime = start + timedelta(seconds=5 * offset)
            timestamp = base_timestamp_ms + 5_000 * offset
            if timestamp_rollback and module_index == 1 and offset >= 6:
                timestamp -= 3_600_000

            phase_voltages = [230.0, 231.0, 229.0]
            phase_pf = [95.0, 95.0, 95.0]
            if anomaly_mode == "all":
                phase_pf = [80.0, 80.0, 80.0]
            elif anomaly_mode == "mixed":
                if module_index == 0 and offset == 1:
                    phase_pf = [80.0, 80.0, 80.0]
                elif module_index == 1 and offset == 3:
                    phase_voltages = [205.0, 205.0, 205.0]
                elif module_index == 1 and offset == 4:
                    phase_voltages = [190.0, 231.0, 229.0]

            records.append(
                {
                    MODULE_COL: module,
                    "timestamp": timestamp,
                    "localtime": int(local_datetime.strftime("%Y%m%d%H%M%S")),
                    "operation": 1,
                    "voltageR": phase_voltages[0],
                    "voltageS": phase_voltages[1],
                    "voltageT": phase_voltages[2],
                    "voltageRS": 398.0,
                    "voltageST": 400.0,
                    "voltageTR": 399.0,
                    "currentR": 10.0,
                    "currentS": 11.0,
                    "currentT": 9.0,
                    "activePower": float(100 * (module_index + 1) + offset),
                    "powerFactorR": phase_pf[0],
                    "powerFactorS": phase_pf[1],
                    "powerFactorT": phase_pf[2],
                    "reactivePowerLagging": 20.0,
                    "accumActiveEnergy": 1_000 + 100 * module_index + offset,
                }
            )

    frame = pd.DataFrame(records, columns=REQUIRED_COLUMNS)
    if frame.shape != (24, 19):
        raise AssertionError(f"unexpected fixture shape: {frame.shape}")
    path.parent.mkdir(parents=True, exist_ok=True)
    frame.to_csv(path, index=False)


def _field_name(instance: object, *candidates: str) -> str:
    names = {field.name for field in dataclasses.fields(instance)}
    for candidate in candidates:
        if candidate in names:
            return candidate
    raise AssertionError(
        f"{type(instance).__name__} needs one of these fields: {candidates}"
    )


def replace_scan_config(config: object, **changes: object) -> object:
    aliases = {
        "chunk_size_rows": ("chunk_size_rows", "chunksize"),
        "sample_per_chunk": ("sample_per_chunk",),
        "sample_per_module": ("sample_per_module",),
        "row_anomaly_cache_max_rows": (
            "row_anomaly_cache_max_rows",
            "max_anomaly_rows",
            "anomaly_cache_max_rows",
        ),
        "window_minutes": ("window_minutes",),
        "expected_interval_seconds": ("expected_interval_seconds",),
        "min_window_coverage": ("min_window_coverage",),
        "random_seed": ("random_seed",),
        "thresholds": ("thresholds",),
    }
    normalized = {
        _field_name(config, *aliases[key]): value for key, value in changes.items()
    }
    return dataclasses.replace(config, **normalized)


def replace_thresholds(thresholds: object, **changes: float) -> object:
    aliases = {
        "pf_low": ("pf_low", "pf_low_threshold"),
        "mean_phase_voltage_low": (
            "mean_phase_voltage_low",
            "mean_phase_voltage_low_threshold",
        ),
        "any_phase_voltage_severe": (
            "any_phase_voltage_severe",
            "any_phase_voltage_severe_threshold",
        ),
        "current_unbalance_reference": ("current_unbalance_reference",),
        "line_voltage_unbalance_reference": (
            "line_voltage_unbalance_reference",
        ),
    }
    normalized = {
        _field_name(thresholds, *aliases[key]): value
        for key, value in changes.items()
    }
    return dataclasses.replace(thresholds, **normalized)


def canonical_frame(frame: pd.DataFrame) -> pd.DataFrame:
    sort_columns = [
        column
        for column in (MODULE_COL, "window_start", "localtime", "timestamp")
        if column in frame.columns
    ]
    if sort_columns:
        frame = frame.sort_values(sort_columns, kind="mergesort")
    return frame.reset_index(drop=True)


def scan_source(result: object) -> str:
    return str(getattr(result, "data_source")).strip().lower().replace("_", " ")


def assert_scan_source(test: unittest.TestCase, result: object) -> None:
    test.assertIn(scan_source(result), {"scan", "full scan"})


def cache_fingerprint(metadata: dict[str, Any]) -> str:
    value = metadata.get("cache_fingerprint")
    if not isinstance(value, str):
        raise AssertionError("metadata.cache_fingerprint must be a string")
    return value


def nested_strings(value: object) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        strings: list[str] = []
        for key, item in value.items():
            strings.extend(nested_strings(key))
            strings.extend(nested_strings(item))
        return strings
    if isinstance(value, (list, tuple)):
        strings = []
        for item in value:
            strings.extend(nested_strings(item))
        return strings
    return []


def corrupt_cache_file(path: Path) -> bytes:
    """Change one byte without changing file size or merely appending junk."""

    payload = bytearray(path.read_bytes())
    if path.name.endswith(".json"):
        marker = b'"cache_fingerprint"'
        marker_index = payload.find(marker)
        if marker_index < 0:
            raise AssertionError(f"cache fingerprint not found in {path.name}")
        value_start = payload.find(b'"', marker_index + len(marker)) + 1
        if value_start <= 0:
            raise AssertionError(f"cache fingerprint value not found in {path.name}")
        index = value_start
    else:
        index = payload.find(b"\n") + 1
        while index < len(payload) and payload[index] not in b"0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz":
            index += 1
    if index <= 0 or index >= len(payload):
        raise AssertionError(f"no mutable cache byte found in {path.name}")
    payload[index] = ord("0") if payload[index] != ord("0") else ord("1")
    corrupted = bytes(payload)
    path.write_bytes(corrupted)
    return corrupted


class EfficiencyScannerSyntheticTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        import rtu_efficiency_scan as scanner

        cls.scanner = scanner

    def paths(self, data_path: Path, output_dir: Path) -> object:
        return self.scanner.ScanPaths(data_path=data_path, output_dir=output_dir)

    def config(
        self,
        *,
        chunk_size_rows: int = 5,
        anomaly_cap: int = 100,
        thresholds: object | None = None,
    ) -> object:
        default = self.scanner.DEFAULT_SCAN_CONFIG
        return replace_scan_config(
            default,
            chunk_size_rows=chunk_size_rows,
            sample_per_chunk=4,
            sample_per_module=4,
            row_anomaly_cache_max_rows=anomaly_cap,
            window_minutes=1,
            expected_interval_seconds=5,
            min_window_coverage=0.8,
            random_seed=20250714,
            thresholds=thresholds or default.thresholds,
        )

    def run_scan(
        self,
        data_path: Path,
        output_dir: Path,
        *,
        config: object | None = None,
        force_rescan: bool = False,
    ) -> object:
        return self.scanner.load_or_scan(
            self.paths(data_path, output_dir),
            config=config or self.config(),
            force_rescan=force_rescan,
            progress=None,
        )

    def assert_frames_equal(self, left: pd.DataFrame, right: pd.DataFrame) -> None:
        pd.testing.assert_frame_equal(
            canonical_frame(left),
            canonical_frame(right),
            check_dtype=False,
            check_exact=False,
            rtol=1e-7,
            atol=1e-9,
        )

    def assert_public_dtypes(self, result: object) -> None:
        for frame_name in ("windows", "valid_windows"):
            frame = getattr(result, frame_name)
            self.assertTrue(
                pd.api.types.is_datetime64_any_dtype(frame["window_start"]),
                f"{frame_name}.window_start must be datetime64",
            )
        for frame_name in ("sample", "anomalies"):
            frame = getattr(result, frame_name)
            self.assertTrue(
                pd.api.types.is_datetime64_any_dtype(frame["local_datetime"]),
                f"{frame_name}.local_datetime must be datetime64",
            )
        self.assertEqual(str(result.anomalies["localtime"].dtype), "Int64")
        for column in (
            "low_pf_flag",
            "low_mean_voltage_flag",
            "severe_phase_voltage_flag",
        ):
            self.assertTrue(pd.api.types.is_bool_dtype(result.anomalies[column]))

    def assert_no_absolute_path(self, value: object, root: Path) -> None:
        serialized = json.dumps(value, ensure_ascii=False, sort_keys=True, default=str)
        self.assertNotIn(str(root.resolve()), serialized)
        self.assertNotIn(str(PROJECT_ROOT.resolve()), serialized)
        absolute_values = [
            item for item in nested_strings(value) if Path(item).is_absolute()
        ]
        self.assertEqual(absolute_values, [])

    def assert_private_cli_summary(self, value: object, root: Path) -> None:
        self.assert_no_absolute_path(value, root)
        serialized = json.dumps(value, ensure_ascii=False, sort_keys=True, default=str)
        for module in RAW_MODULE_NAMES:
            self.assertNotIn(module, serialized)

    def test_import_is_quiet_and_has_no_working_directory_side_effects(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            env = os.environ.copy()
            env["PYTHONPATH"] = os.pathsep.join(
                filter(None, (str(PROJECT_ROOT), env.get("PYTHONPATH")))
            )
            completed = subprocess.run(
                [sys.executable, "-c", "import rtu_efficiency_scan"],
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

    def test_config_paths_are_separate_and_output_dir_is_not_fingerprinted(self) -> None:
        self.assertTrue(dataclasses.is_dataclass(self.scanner.ThresholdConfig))
        self.assertTrue(dataclasses.is_dataclass(self.scanner.ScanConfig))
        self.assertTrue(dataclasses.is_dataclass(self.scanner.ScanPaths))
        self.assertIsInstance(
            self.scanner.DEFAULT_SCAN_CONFIG.thresholds,
            self.scanner.ThresholdConfig,
        )
        self.assertTrue(callable(self.scanner.cli))
        config_fields = {field.name for field in dataclasses.fields(self.scanner.ScanConfig)}
        path_fields = {field.name for field in dataclasses.fields(self.scanner.ScanPaths)}
        self.assertFalse({"data_path", "output_dir"} & config_fields)
        self.assertTrue({"data_path", "output_dir"}.issubset(path_fields))

        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            data_path = root / "tiny.csv"
            write_tiny_rtu_csv(data_path)
            config = self.config()

            first = self.run_scan(data_path, root / "out-a", config=config)
            second = self.run_scan(data_path, root / "out-b", config=config)

            assert_scan_source(self, first)
            assert_scan_source(self, second)
            self.assertEqual(
                cache_fingerprint(first.metadata),
                cache_fingerprint(second.metadata),
            )
            self.assert_no_absolute_path(first.metadata, root)
            self.assert_no_absolute_path(second.metadata, root)

    def test_first_load_scans_second_load_uses_cache_and_core_counts_are_exact(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            data_path = root / "tiny.csv"
            output_dir = root / "outputs"
            write_tiny_rtu_csv(data_path)

            first = self.run_scan(data_path, output_dir)
            second = self.run_scan(data_path, output_dir)

            assert_scan_source(self, first)
            self.assertEqual(scan_source(second), "cache")
            self.assertEqual(first.metadata["rows"], 24)
            self.assertEqual(first.metadata["columns"], 19)
            self.assertEqual(len(first.windows), 2)
            self.assertEqual(len(first.valid_windows), 2)
            self.assertEqual(first.windows["rows"].astype(int).tolist(), [12, 12])

            integration = first.metadata["power_integration"]
            self.assertEqual(integration["axis"], "localtime")
            self.assertEqual(integration["method"], "left_rectangle")
            self.assertEqual(integration["valid_intervals"], 22)
            self.assertEqual(integration["excluded_intervals"], 0)
            module_energy = first.metadata["module_energy"]
            for module_index, module in enumerate(RAW_MODULE_NAMES):
                expected_left_sum = sum(
                    100 * (module_index + 1) + offset for offset in range(11)
                )
                self.assertEqual(module_energy[module]["rows"], 12)
                self.assertEqual(
                    module_energy[module]["integrated_interval_count"],
                    11,
                )
                self.assertEqual(module_energy[module]["excluded_interval_count"], 0)
                self.assertAlmostEqual(
                    module_energy[module]["integrated_active_power_native_hours"],
                    expected_left_sum * 5 / 3_600,
                )

            self.assertEqual(len(first.anomalies), 3)
            anomaly_cache = first.metadata["row_anomaly_cache"]
            self.assertEqual(anomaly_cache["matched_rows"], 3)
            self.assertEqual(anomaly_cache["cached_rows"], 3)
            self.assertEqual(anomaly_cache["dropped_rows"], 0)
            self.assertFalse(anomaly_cache["truncated"])
            self.assertEqual(len(first.timestamp_anomalies), 1)
            self.assertEqual(
                int(first.timestamp_anomalies.iloc[0]["diff_ms"]),
                -3_595_000,
            )

            for attribute in (
                "window_cache_path",
                "sample_cache_path",
                "anomaly_cache_path",
                "timestamp_anomaly_cache_path",
                "metadata_cache_path",
            ):
                self.assertTrue(Path(getattr(first, attribute)).is_file())

            for attribute in (
                "windows",
                "valid_windows",
                "sample",
                "anomalies",
                "timestamp_anomalies",
            ):
                pd.testing.assert_frame_equal(
                    canonical_frame(getattr(first, attribute)),
                    canonical_frame(getattr(second, attribute)),
                    check_dtype=True,
                    check_exact=True,
                )
            self.assert_public_dtypes(first)
            self.assert_public_dtypes(second)
            self.assert_no_absolute_path(first.metadata, root)

    def test_threshold_change_invalidates_cache_and_changes_anomaly_count(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            data_path = root / "tiny.csv"
            output_dir = root / "outputs"
            write_tiny_rtu_csv(data_path)
            base_config = self.config()

            first = self.run_scan(data_path, output_dir, config=base_config)
            changed_thresholds = replace_thresholds(
                base_config.thresholds,
                pf_low=75.0,
            )
            changed_config = replace_scan_config(
                base_config,
                thresholds=changed_thresholds,
            )
            changed = self.run_scan(data_path, output_dir, config=changed_config)

            assert_scan_source(self, first)
            assert_scan_source(self, changed)
            self.assertNotEqual(
                cache_fingerprint(first.metadata),
                cache_fingerprint(changed.metadata),
            )
            self.assertEqual(first.metadata["row_anomaly_cache"]["matched_rows"], 3)
            self.assertEqual(changed.metadata["row_anomaly_cache"]["matched_rows"], 2)

    def test_corrupted_cache_artifact_forces_a_rescan(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            data_path = root / "tiny.csv"
            output_dir = root / "outputs"
            write_tiny_rtu_csv(data_path)

            current = self.run_scan(data_path, output_dir)
            attributes = (
                "window_cache_path",
                "sample_cache_path",
                "anomaly_cache_path",
                "timestamp_anomaly_cache_path",
                "metadata_cache_path",
            )
            for attribute in attributes:
                with self.subTest(cache_artifact=attribute):
                    cache_path = Path(getattr(current, attribute))
                    original_size = cache_path.stat().st_size
                    corrupted = corrupt_cache_file(cache_path)
                    self.assertEqual(cache_path.stat().st_size, original_size)
                    current = self.run_scan(data_path, output_dir)

                    assert_scan_source(self, current)
                    self.assertEqual(current.metadata["rows"], 24)
                    self.assertEqual(len(current.windows), 2)
                    self.assertNotEqual(cache_path.read_bytes(), corrupted)

    def test_core_aggregates_do_not_depend_on_chunk_size(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            data_path = root / "tiny.csv"
            write_tiny_rtu_csv(data_path)
            first = self.run_scan(
                data_path,
                root / "out-5",
                config=self.config(chunk_size_rows=5),
            )
            second = self.run_scan(
                data_path,
                root / "out-6",
                config=self.config(chunk_size_rows=6),
            )

            self.assert_frames_equal(first.windows, second.windows)
            self.assert_frames_equal(first.valid_windows, second.valid_windows)
            self.assert_frames_equal(first.anomalies, second.anomalies)
            self.assert_frames_equal(
                first.timestamp_anomalies,
                second.timestamp_anomalies,
            )
            for key in (
                "rows",
                "columns",
                "module_counts",
                "operation_counts",
                "missing_counts",
                "quality_counts",
                "timestamp_interval_counts_ms",
                "timestamp_duplicate_key_excess_estimate",
                "timestamp_duplicate_rows_in_groups_estimate",
                "power_integration",
                "module_energy",
            ):
                self.assertEqual(first.metadata[key], second.metadata[key])
            for key in ("matched_rows", "cached_rows", "dropped_rows", "truncated"):
                self.assertEqual(
                    first.metadata["row_anomaly_cache"][key],
                    second.metadata["row_anomaly_cache"][key],
                )

    def test_bounded_and_zero_anomaly_caches_preserve_exact_metadata(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)

            all_path = root / "all.csv"
            write_tiny_rtu_csv(all_path, anomaly_mode="all")
            bounded = self.run_scan(
                all_path,
                root / "bounded",
                config=self.config(anomaly_cap=5),
            )
            bounded_info = bounded.metadata["row_anomaly_cache"]
            self.assertEqual(len(bounded.anomalies), 5)
            self.assertEqual(bounded_info["matched_rows"], 24)
            self.assertEqual(bounded_info["cached_rows"], 5)
            self.assertEqual(bounded_info["dropped_rows"], 19)
            self.assertTrue(bounded_info["truncated"])
            self.assertEqual(bounded_info["max_rows"], 5)
            self.assertEqual(bounded_info["retention_policy"], "source_order_head")
            self.assertEqual(
                bounded.anomalies[MODULE_COL].astype(str).tolist(),
                [RAW_MODULE_NAMES[0]] * 5,
            )
            self.assertEqual(
                bounded.anomalies["localtime"].astype(int).tolist(),
                [
                    int((datetime(2025, 3, 9, 2, 59) + timedelta(seconds=5 * i)).strftime("%Y%m%d%H%M%S"))
                    for i in range(5)
                ],
            )
            self.assertEqual(
                bounded.anomalies["activePower"].astype(float).tolist(),
                [100.0, 101.0, 102.0, 103.0, 104.0],
            )

            none_path = root / "none.csv"
            write_tiny_rtu_csv(none_path, anomaly_mode="none")
            zero = self.run_scan(none_path, root / "zero")
            zero_info = zero.metadata["row_anomaly_cache"]
            self.assertTrue(zero.anomalies.empty)
            self.assertEqual(zero_info["matched_rows"], 0)
            self.assertEqual(zero_info["cached_rows"], 0)
            self.assertEqual(zero_info["dropped_rows"], 0)
            self.assertFalse(zero_info["truncated"])
            from rtu_efficiency import ANOMALY_COLUMNS

            self.assertEqual(zero.anomalies.columns.tolist(), ANOMALY_COLUMNS)

    def test_cli_help_scan_cache_json_and_api_parity(self) -> None:
        env = os.environ.copy()
        env["PYTHONPATH"] = os.pathsep.join(
            filter(None, (str(PROJECT_ROOT), env.get("PYTHONPATH")))
        )
        help_result = subprocess.run(
            [sys.executable, "-m", "rtu_efficiency_scan", "--help"],
            cwd=PROJECT_ROOT,
            env=env,
            check=False,
            capture_output=True,
            text=True,
        )
        self.assertEqual(help_result.returncode, 0, help_result.stderr)
        self.assertIn("--data-path", help_result.stdout)
        self.assertIn("--output-dir", help_result.stdout)
        self.assertIn("--force-rescan", help_result.stdout)

        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            data_path = root / "tiny.csv"
            output_dir = root / "outputs"
            write_tiny_rtu_csv(data_path)
            command = [
                sys.executable,
                "-m",
                "rtu_efficiency_scan",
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
            second = subprocess.run(
                command,
                cwd=PROJECT_ROOT,
                env=env,
                check=False,
                capture_output=True,
                text=True,
            )
            self.assertEqual(first.returncode, 0, first.stderr)
            self.assertEqual(second.returncode, 0, second.stderr)
            for completed in (first, second):
                self.assertNotIn(str(root.resolve()), completed.stderr)
                for module in RAW_MODULE_NAMES:
                    self.assertNotIn(module, completed.stderr)
            first_payload = json.loads(first.stdout)
            second_payload = json.loads(second.stdout)
            self.assertIn(
                str(first_payload["data_source"]).lower().replace("_", " "),
                {"scan", "full scan"},
            )
            self.assertEqual(
                str(second_payload["data_source"]).lower().replace("_", " "),
                "cache",
            )

            cli_api_result = self.scanner.load_or_scan(
                self.paths(data_path, output_dir),
                config=self.scanner.DEFAULT_SCAN_CONFIG,
                progress=None,
            )
            api_result = self.scanner.load_or_scan(
                self.paths(data_path, root / "api-outputs"),
                config=self.scanner.DEFAULT_SCAN_CONFIG,
                progress=None,
            )
            self.assertEqual(scan_source(cli_api_result), "cache")
            assert_scan_source(self, api_result)
            for attribute in (
                "windows",
                "valid_windows",
                "sample",
                "anomalies",
                "timestamp_anomalies",
            ):
                self.assert_frames_equal(
                    getattr(cli_api_result, attribute),
                    getattr(api_result, attribute),
                )
            self.assertEqual(first_payload["rows"], api_result.metadata["rows"])
            self.assertEqual(first_payload["windows"], len(api_result.windows))
            self.assertEqual(
                first_payload["valid_windows"],
                len(api_result.valid_windows),
            )
            self.assertEqual(
                first_payload["anomalies_matched"],
                api_result.metadata["row_anomaly_cache"]["matched_rows"],
            )
            self.assertEqual(
                first_payload["cache_fingerprint"],
                cache_fingerprint(api_result.metadata),
            )
            for key in (
                "rows",
                "columns",
                "quality_counts",
                "power_integration",
                "module_energy",
                "row_anomaly_cache",
            ):
                self.assertEqual(
                    cli_api_result.metadata[key],
                    api_result.metadata[key],
                )
            self.assert_private_cli_summary(first_payload, root)
            self.assert_private_cli_summary(second_payload, root)
            self.assert_no_absolute_path(cli_api_result.metadata, root)
            self.assert_no_absolute_path(api_result.metadata, root)


if __name__ == "__main__":
    unittest.main()
