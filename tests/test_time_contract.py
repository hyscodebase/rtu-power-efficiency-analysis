from __future__ import annotations

import csv
import json
import unittest
from collections import Counter
from datetime import datetime
from pathlib import Path

import pandas as pd

import rtu_eda


ROOT = Path(__file__).resolve().parents[1]
METADATA_PATH = ROOT / "eda_outputs" / "eda_metadata.json"
INTERVAL_COUNTS_PATH = ROOT / "eda_outputs" / "timestamp_interval_counts.csv"
OFFSET_COUNTS_PATH = ROOT / "eda_outputs" / "timestamp_localtime_offset_counts.csv"
ANOMALIES_PATH = ROOT / "eda_outputs" / "timestamp_anomalies.csv"


def read_count_csv(path: Path, key_column: str) -> dict[int, int]:
    with path.open(encoding="utf-8", newline="") as handle:
        return {
            int(row[key_column]): int(row["rows"])
            for row in csv.DictReader(handle)
        }


class TimeContractArtifactTests(unittest.TestCase):
    """Validate the time contract from small, committed full-scan summaries."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.metadata = json.loads(METADATA_PATH.read_text(encoding="utf-8"))
        cls.interval_counts = read_count_csv(
            INTERVAL_COUNTS_PATH, "timestamp_diff_ms"
        )
        cls.offset_counts = read_count_csv(OFFSET_COUNTS_PATH, "offset_seconds")
        with ANOMALIES_PATH.open(encoding="utf-8", newline="") as handle:
            cls.anomalies = list(csv.DictReader(handle))

    def test_full_scan_records_one_identical_rollback_per_module(self) -> None:
        module_count = self.metadata["module_count"]
        rollback_ms = -3_595_000

        self.assertEqual(module_count, 13)
        self.assertEqual(len(self.anomalies), module_count)
        self.assertEqual(
            len({row["module(equipment)"] for row in self.anomalies}),
            module_count,
        )
        self.assertEqual(
            {int(row["diff_ms"]) for row in self.anomalies}, {rollback_ms}
        )
        self.assertEqual(self.interval_counts[rollback_ms], module_count)
        self.assertEqual(
            self.metadata["quality"]["non_positive_timestamp_steps"],
            module_count,
        )

        for row in self.anomalies:
            previous_local = datetime.fromisoformat(row["prev_localtime_dt"])
            current_local = datetime.fromisoformat(row["curr_localtime_dt"])
            self.assertEqual((current_local - previous_local).total_seconds(), 5)
            self.assertEqual(row["prev_timestamp_dt"], "2025-03-09 10:59:55")
            self.assertEqual(row["curr_timestamp_dt"], "2025-03-09 10:00:00")

    def test_observed_offset_counts_cover_every_row(self) -> None:
        expected_offsets = {
            28_800: 22_042_800,
            25_200: 11_653_213,
        }

        self.assertEqual(self.offset_counts, expected_offsets)
        self.assertEqual(
            sum(self.offset_counts.values()), self.metadata["total_rows"]
        )
        self.assertEqual(self.metadata["total_rows"], 33_696_013)
        self.assertEqual(
            {
                int(offset): count
                for offset, count in self.metadata[
                    "timestamp_localtime_offsets_seconds"
                ].items()
            },
            expected_offsets,
        )

    def test_non_adjacent_duplicate_estimate_is_not_adjacent_count(self) -> None:
        cadence_ms = 5_000
        rollback_ms = -3_595_000
        rollback_count = self.interval_counts[rollback_ms]

        self.assertEqual(self.interval_counts[cadence_ms], 33_695_987)
        self.assertEqual(
            sum(self.interval_counts.values()),
            self.metadata["total_rows"] - self.metadata["module_count"],
        )
        self.assertEqual(
            self.metadata["quality"]["adjacent_duplicate_timestamp_steps"], 0
        )

        repeated_keys_per_module = (abs(rollback_ms) // cadence_ms) + 1
        estimated_duplicate_keys = repeated_keys_per_module * rollback_count
        estimated_rows_participating = estimated_duplicate_keys * 2
        estimated_excess_occurrences = (
            estimated_rows_participating - estimated_duplicate_keys
        )

        self.assertEqual(repeated_keys_per_module, 720)
        self.assertEqual(estimated_duplicate_keys, 9_360)
        self.assertEqual(estimated_rows_participating, 18_720)
        self.assertEqual(estimated_excess_occurrences, 9_360)
        self.assertNotEqual(
            estimated_duplicate_keys,
            self.metadata["quality"]["adjacent_duplicate_timestamp_steps"],
        )

    def test_documented_policy_uses_localtime_and_forbids_silent_dedup(self) -> None:
        dataset_contract = (ROOT / "DATASET.md").read_text(encoding="utf-8")
        report = (ROOT / "RTU_DATA_EDA_REPORT.md").read_text(encoding="utf-8")

        self.assertIn("분석 달력 축은 `localtime`", dataset_contract)
        self.assertIn("DST 적용 여부", dataset_contract)
        self.assertIn("조용히 제거하거나 합치지 않는다", dataset_contract)
        self.assertIn("비인접 중복 `(module(equipment), timestamp)` 키 | 9,360개", dataset_contract)

        self.assertIn("## Time-axis Contract", report)
        self.assertIn("Silent timestamp-based deduplication", report)
        self.assertIn(
            "Estimated non-adjacent duplicate `(module(equipment), timestamp)` keys: **9,360**",
            report,
        )

    def test_report_generator_preserves_the_time_contract(self) -> None:
        payload = {
            **self.metadata,
            "numeric_summary": pd.read_csv(ROOT / "eda_outputs" / "numeric_summary.csv"),
            "module_summary": pd.read_csv(ROOT / "eda_outputs" / "module_summary.csv"),
            "missing_summary": pd.read_csv(ROOT / "eda_outputs" / "missing_summary.csv"),
            "timestamp_anomalies": pd.read_csv(ANOMALIES_PATH),
            "operation_counts": Counter(self.metadata["operation_counts"]),
            "interval_counts": Counter(self.interval_counts),
            "offset_counts": Counter(self.offset_counts),
            "generated_files": [],
        }

        generated_report = rtu_eda.build_report(payload)

        self.assertIn("## Time-axis Contract", generated_report)
        self.assertIn("Silent timestamp-based deduplication", generated_report)
        self.assertIn(
            "Estimated non-adjacent duplicate `(module(equipment), timestamp)` keys: **9,360**",
            generated_report,
        )


if __name__ == "__main__":
    unittest.main()
