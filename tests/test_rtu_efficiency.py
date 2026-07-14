from __future__ import annotations

import json
import unittest
from pathlib import Path

import pandas as pd

from rtu_efficiency_analysis import (
    ANOMALY_RUN_COLUMNS,
    ANOMALY_RUN_SUMMARY_COLUMNS,
    build_anomaly_run_tables,
    build_monthly_anomaly_exposure,
    build_result_markdown,
)
from rtu_efficiency import (
    ANOMALY_COLUMNS,
    LocaltimePowerIntegrationState,
    combine_anomaly_parts,
    update_localtime_power_integration,
)
from rtu_units import UnitConfig


MODULE_COL = "module(equipment)"
LOCALTIME_COL = "localtime"
POWER_COL = "activePower"


def integration_frame(
    modules: list[str],
    localtimes: list[int],
    powers: list[float],
    *,
    timestamps: list[int] | None = None,
) -> pd.DataFrame:
    payload: dict[str, list[object]] = {
        MODULE_COL: modules,
        LOCALTIME_COL: localtimes,
        POWER_COL: powers,
    }
    if timestamps is not None:
        payload["timestamp"] = timestamps
    return pd.DataFrame(payload)


def anomaly_frame(rows: list[dict[str, object]]) -> pd.DataFrame:
    normalized = []
    for row in rows:
        values = {column: None for column in ANOMALY_COLUMNS}
        values.update(row)
        normalized.append(values)
    return pd.DataFrame(normalized, columns=[*ANOMALY_COLUMNS, "extra"]).assign(
        extra="ignored"
    )


class LocaltimePowerIntegrationTests(unittest.TestCase):
    def test_three_points_form_exactly_two_left_rectangles(self) -> None:
        frame = integration_frame(
            ["A", "A", "A"],
            [20241201000000, 20241201000005, 20241201000010],
            [10.0, 20.0, 40.0],
        )

        state = update_localtime_power_integration(frame)

        self.assertEqual(state.valid_interval_count_by_module["A"], 2)
        self.assertEqual(state.excluded_interval_count_by_module["A"], 0)
        self.assertAlmostEqual(
            state.integrated_power_native_hours_by_module["A"],
            (10.0 + 20.0) * 5 / 3600,
        )

    def test_one_chunk_and_multiple_chunks_produce_identical_state(self) -> None:
        frame = integration_frame(
            ["A", "A", "A", "A"],
            [
                20241201000000,
                20241201000005,
                20241201000010,
                20241201000015,
            ],
            [10.0, 20.0, 30.0, 40.0],
        )
        one_chunk = update_localtime_power_integration(frame)

        split_state = LocaltimePowerIntegrationState()
        for part in (frame.iloc[:1], frame.iloc[1:3], frame.iloc[3:]):
            split_state = update_localtime_power_integration(part, split_state)

        self.assertEqual(
            split_state.valid_interval_count_by_module,
            one_chunk.valid_interval_count_by_module,
        )
        self.assertEqual(
            split_state.excluded_interval_count_by_module,
            one_chunk.excluded_interval_count_by_module,
        )
        self.assertEqual(
            split_state.previous_point_by_module,
            one_chunk.previous_point_by_module,
        )
        self.assertAlmostEqual(
            split_state.integrated_power_native_hours_by_module["A"],
            one_chunk.integrated_power_native_hours_by_module["A"],
        )

    def test_timestamp_rollback_does_not_break_continuous_localtime(self) -> None:
        frame = integration_frame(
            ["A", "A", "A"],
            [20250309025955, 20250309030000, 20250309030005],
            [100.0, 200.0, 300.0],
            timestamps=[1741507195000, 1741503600000, 1741503605000],
        )

        state = update_localtime_power_integration(frame)

        self.assertEqual(state.valid_interval_count_by_module["A"], 2)
        self.assertEqual(state.excluded_interval_count_by_module["A"], 0)
        self.assertAlmostEqual(
            state.integrated_power_native_hours_by_module["A"],
            (100.0 + 200.0) * 5 / 3600,
        )

    def test_ten_second_localtime_gap_is_excluded(self) -> None:
        frame = integration_frame(
            ["A", "A", "A"],
            [20241201000000, 20241201000005, 20241201000015],
            [10.0, 20.0, 30.0],
        )

        state = update_localtime_power_integration(frame)

        self.assertEqual(state.valid_interval_count_by_module["A"], 1)
        self.assertEqual(state.excluded_interval_count_by_module["A"], 1)
        self.assertAlmostEqual(
            state.integrated_power_native_hours_by_module["A"],
            10.0 * 5 / 3600,
        )

    def test_invalid_and_non_increasing_localtime_are_excluded(self) -> None:
        frame = pd.DataFrame(
            {
                MODULE_COL: ["A", "A", "A", "A"],
                LOCALTIME_COL: [
                    20241201000000,
                    20241201000000,
                    None,
                    20241201000005,
                ],
                POWER_COL: [10.0, 20.0, 30.0, 40.0],
            }
        )

        state = update_localtime_power_integration(frame)

        self.assertEqual(state.valid_interval_count_by_module["A"], 0)
        self.assertEqual(state.excluded_interval_count_by_module["A"], 3)
        self.assertEqual(
            state.integrated_power_native_hours_by_module["A"],
            0.0,
        )

    def test_interleaved_modules_are_integrated_independently(self) -> None:
        frame = integration_frame(
            ["A", "B", "A", "B", "A", "B"],
            [
                20241201000000,
                20241201000000,
                20241201000005,
                20241201000005,
                20241201000010,
                20241201000010,
            ],
            [10.0, 100.0, 20.0, 200.0, 30.0, 300.0],
        )

        state = update_localtime_power_integration(frame.iloc[:3])
        state = update_localtime_power_integration(frame.iloc[3:], state)

        self.assertEqual(state.valid_interval_count_by_module, {"A": 2, "B": 2})
        self.assertEqual(state.excluded_interval_count_by_module, {"A": 0, "B": 0})
        self.assertAlmostEqual(
            state.integrated_power_native_hours_by_module["A"],
            (10.0 + 20.0) * 5 / 3600,
        )
        self.assertAlmostEqual(
            state.integrated_power_native_hours_by_module["B"],
            (100.0 + 200.0) * 5 / 3600,
        )


class AnomalyCombinationTests(unittest.TestCase):
    def test_zero_anomaly_parts_return_header_schema(self) -> None:
        for parts in ([], [pd.DataFrame()]):
            with self.subTest(parts=len(parts)):
                combined = combine_anomaly_parts(parts)
                self.assertTrue(combined.empty)
                self.assertEqual(combined.columns.tolist(), ANOMALY_COLUMNS)
                self.assertTrue(
                    pd.api.types.is_datetime64_any_dtype(
                        combined["local_datetime"].dtype
                    )
                )
                self.assertTrue(
                    pd.api.types.is_bool_dtype(combined["low_pf_flag"].dtype)
                )

    def test_nonempty_parts_are_sorted_and_have_exact_schema(self) -> None:
        later = anomaly_frame(
            [
                {
                    MODULE_COL: "B",
                    LOCALTIME_COL: 20241201000005,
                    "local_datetime": pd.Timestamp("2024-12-01 00:00:05"),
                    POWER_COL: 20.0,
                },
                {
                    MODULE_COL: "A",
                    LOCALTIME_COL: 20241201000010,
                    "local_datetime": pd.Timestamp("2024-12-01 00:00:10"),
                    POWER_COL: 30.0,
                },
            ]
        )
        earlier = anomaly_frame(
            [
                {
                    MODULE_COL: "A",
                    LOCALTIME_COL: 20241201000000,
                    "local_datetime": pd.Timestamp("2024-12-01 00:00:00"),
                    POWER_COL: 10.0,
                }
            ]
        )

        combined = combine_anomaly_parts([later, earlier])

        self.assertEqual(combined.columns.tolist(), ANOMALY_COLUMNS)
        self.assertEqual(
            list(zip(combined[MODULE_COL], combined[LOCALTIME_COL])),
            [
                ("A", 20241201000000),
                ("A", 20241201000010),
                ("B", 20241201000005),
            ],
        )
        self.assertNotIn("extra", combined.columns)


class DetailedNotebookEdgeCaseTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        notebook_path = Path(__file__).parents[1] / "RTU_Power_Efficiency_Analysis.ipynb"
        cls.notebook = json.loads(notebook_path.read_text(encoding="utf-8"))

    def test_zero_anomaly_monthly_and_run_pipeline_keeps_schemas(self) -> None:
        anomaly_runs, run_summary = build_anomaly_run_tables(
            combine_anomaly_parts([]),
            {
                "matched_rows": 0,
                "cached_rows": 0,
                "dropped_rows": 0,
                "truncated": False,
            },
            expected_interval_seconds=5,
        )
        monthly = build_monthly_anomaly_exposure(
            pd.DataFrame(
                {
                    MODULE_COL: ["A"],
                    "window_start": [pd.Timestamp("2025-01-01 00:00:00")],
                    "rows": [180],
                    "low_pf_count": [0],
                    "low_voltage_count": [0],
                }
            )
        )

        self.assertTrue(anomaly_runs.empty)
        self.assertEqual(anomaly_runs.columns.tolist(), list(ANOMALY_RUN_COLUMNS))
        self.assertTrue(run_summary.empty)
        self.assertEqual(
            run_summary.columns.tolist(), list(ANOMALY_RUN_SUMMARY_COLUMNS)
        )
        self.assertTrue(pd.api.types.is_integer_dtype(monthly["low_pf_rows"]))
        self.assertTrue(
            pd.api.types.is_integer_dtype(monthly["low_voltage_rows"])
        )
        self.assertEqual(int(monthly.iloc[0]["low_pf_rows"]), 0)
        self.assertEqual(int(monthly.iloc[0]["low_voltage_rows"]), 0)

    def test_truncated_run_cache_keeps_monthly_counts_exact_from_windows(self) -> None:
        retained = combine_anomaly_parts(
            [
                anomaly_frame(
                    [
                        {
                            MODULE_COL: "A",
                            LOCALTIME_COL: 20250101000000,
                            "local_datetime": pd.Timestamp("2025-01-01 00:00:00"),
                            POWER_COL: 10.0,
                            "pf_mean_pct": 80.0,
                            "mean_phase_voltage": 220.0,
                            "low_pf_flag": True,
                            "low_mean_voltage_flag": False,
                            "severe_phase_voltage_flag": False,
                        }
                    ]
                )
            ]
        )
        _, run_summary = build_anomaly_run_tables(
            retained,
            {
                "matched_rows": 15,
                "cached_rows": 1,
                "dropped_rows": 14,
                "truncated": True,
            },
            expected_interval_seconds=5,
        )
        monthly = build_monthly_anomaly_exposure(
            pd.DataFrame(
                {
                    MODULE_COL: ["A"],
                    "window_start": [pd.Timestamp("2025-01-01 00:00:00")],
                    "rows": [15],
                    "low_pf_count": [15],
                    "low_voltage_count": [0],
                }
            )
        ).iloc[0]

        self.assertEqual(int(monthly["low_pf_rows"]), 15)
        self.assertEqual(int(monthly["low_voltage_rows"]), 0)
        self.assertEqual(int(run_summary.iloc[0]["source_cached_rows"]), 1)
        self.assertTrue(bool(run_summary.iloc[0]["source_truncated"]))

    def test_zero_anomaly_result_summary_does_not_name_false_leaders(self) -> None:
        summary = build_result_markdown(
            metadata={
                "rows": 3,
                "module_counts": {"A": 3},
                "missing_counts": {"activePower": 0},
                "operation_counts": {"1": 3},
                "quality_counts": {"timestamp_non_increasing_steps": 0},
                "timestamp_duplicate_key_excess_estimate": 0,
            },
            windows=pd.DataFrame(
                {"window_start": [pd.Timestamp("2025-01-01 00:00:00")]}
            ),
            module_summary=pd.DataFrame(
                {MODULE_COL: ["A"], "diagnostic_exposure_pct": [0.0]}
            ),
            energy_summary=pd.DataFrame(),
            anomaly_runs=pd.DataFrame(columns=["duration_seconds"]),
            anomaly_cache_info={
                "matched_rows": 0,
                "cached_rows": 0,
                "dropped_rows": 0,
                "truncated": False,
            },
            top_risk_windows=pd.DataFrame(
                {
                    MODULE_COL: ["A"],
                    "window_start": [pd.Timestamp("2025-01-01 00:00:00")],
                    "diagnostic_risk_score": [0.5],
                }
            ),
            trend_comparison=pd.DataFrame(
                {
                    MODULE_COL: ["A"],
                    "pf_change_pp": [0.0],
                    "active_power_change_pct": [0.0],
                }
            ),
            unit_config=UnitConfig(),
        )

        self.assertIn("원시행은 **0건**", summary)
        self.assertIn("연속 이상 사건도 생성되지 않았다", summary)
        self.assertNotIn("이상 노출 상위 설비", summary)
        self.assertIsInstance(summary, str)

    def test_detailed_cache_binds_complete_provenance_contract(self) -> None:
        setup_source = "".join(self.notebook["cells"][2]["source"])
        scan_source = "".join(self.notebook["cells"][5]["source"])
        all_code = "\n".join(
            "".join(cell.get("source", []))
            for cell in self.notebook["cells"]
            if cell.get("cell_type") == "code"
        )
        module_source = (
            Path(__file__).parents[1] / "rtu_efficiency_scan.py"
        ).read_text(encoding="utf-8")

        self.assertIn("from rtu_efficiency_scan import", setup_source)
        self.assertIn("from rtu_schema import preflight_rtu_csv", setup_source)
        self.assertIn("schema_report = preflight_rtu_csv(DATA_PATH)", all_code)
        self.assertIn("ScanPaths(", setup_source)
        self.assertIn("load_or_scan(", all_code)
        self.assertNotIn("StreamingAnomalyCsvSink(", all_code)
        self.assertNotIn("build_cache_manifest(", all_code)
        self.assertNotIn("build_provenance(", all_code)
        for definition in (
            "def add_row_features(",
            "def expected_cache_manifest(",
            "def _scan_raw_csv(",
            "def scan_raw_csv(",
            "def load_or_scan(",
        ):
            self.assertNotIn(definition, all_code)
        self.assertNotIn("CACHE_ANALYSIS_CONFIG", scan_source)

        self.assertIn("CACHE_SCHEMA_VERSION = 9", module_source)
        self.assertIn(
            'CACHE_CODE_VERSION = "rtu-efficiency-scan-module-cli-v2"',
            module_source,
        )
        self.assertIn("StreamingAnomalyCsvSink(", module_source)
        self.assertIn("read_anomaly_csv(", module_source)
        self.assertIn('"analysis_code_sha256"', module_source)
        self.assertIn('"provenance": build_provenance(', module_source)
        self.assertIn(
            'known_data_sha256=cache_manifest["raw_file_identity"]["sha256"]',
            module_source,
        )
        for path in (
            "rtu_efficiency_scan.py",
            "rtu_cache.py",
            "rtu_efficiency.py",
            "rtu_provenance.py",
            "rtu_schema.py",
            "rtu_units.py",
        ):
            self.assertIn(path, module_source)


if __name__ == "__main__":
    unittest.main()
