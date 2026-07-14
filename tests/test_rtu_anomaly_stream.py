from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import pandas as pd

from rtu_efficiency import (
    ANOMALY_COLUMNS,
    ANOMALY_DTYPES,
    StreamingAnomalyCsvSink,
    normalize_anomaly_frame,
    read_anomaly_csv,
)


MODULE_COL = "module(equipment)"
LOCALTIME_COL = "localtime"
POWER_COL = "activePower"


def make_anomaly_frame(
    rows: list[tuple[str, int, str, float, bool, bool, bool]],
) -> pd.DataFrame:
    records: list[dict[str, object]] = []
    for (
        module,
        localtime,
        local_datetime,
        power,
        low_pf,
        low_voltage,
        severe_voltage,
    ) in rows:
        record: dict[str, object] = {
            column: 1.0 for column in ANOMALY_COLUMNS
        }
        record.update(
            {
                MODULE_COL: module,
                LOCALTIME_COL: localtime,
                "local_datetime": local_datetime,
                POWER_COL: power,
                "low_pf_flag": low_pf,
                "low_mean_voltage_flag": low_voltage,
                "severe_phase_voltage_flag": severe_voltage,
            }
        )
        records.append(record)
    return pd.DataFrame(records, columns=ANOMALY_COLUMNS)


class StreamingAnomalyCsvSinkTests(unittest.TestCase):
    def assert_canonical_schema(self, frame: pd.DataFrame) -> None:
        self.assertEqual(frame.columns.tolist(), ANOMALY_COLUMNS)
        self.assertEqual(
            {column: str(frame[column].dtype) for column in ANOMALY_COLUMNS},
            ANOMALY_DTYPES,
        )

    def assert_no_partial_files(self, directory: Path, destination: Path) -> None:
        pattern = f".{destination.name}.*.tmp"
        self.assertEqual(list(directory.glob(pattern)), [])

    def test_zero_row_finalize_round_trips_canonical_types(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            destination = root / "anomalies.csv"
            sink = StreamingAnomalyCsvSink(destination)

            metadata = sink.finalize()
            restored = read_anomaly_csv(destination)

            self.assertTrue(restored.empty)
            self.assert_canonical_schema(restored)
            self.assertEqual(
                metadata.to_dict(),
                {
                    "schema_version": 1,
                    "mode": "streaming_csv",
                    "retention_policy": "all_rows",
                    "max_rows": None,
                    "matched_rows": 0,
                    "cached_rows": 0,
                    "dropped_rows": 0,
                    "truncated": False,
                    "peak_buffer_rows": 0,
                    "chunks_seen": 0,
                    "chunks_written": 0,
                },
            )
            self.assertEqual(metadata.total_rows, 0)
            self.assertNotIn("total_rows", metadata.to_dict())
            self.assert_no_partial_files(root, destination)

    def test_chunks_append_directly_and_round_trip_values_and_types(self) -> None:
        first = make_anomaly_frame(
            [
                (
                    "private-module-a",
                    20241201000000,
                    "2024-12-01 00:00:00",
                    1234.5,
                    True,
                    False,
                    False,
                ),
                (
                    "private-module-b",
                    20241201000005,
                    "2024-12-01 00:00:05",
                    2345.5,
                    False,
                    True,
                    False,
                ),
            ]
        )
        second = make_anomaly_frame(
            [
                (
                    "private-module-a",
                    20241201000010,
                    "2024-12-01 00:00:10",
                    3456.5,
                    False,
                    False,
                    True,
                )
            ]
        )

        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            destination = root / "anomalies.csv"
            sink = StreamingAnomalyCsvSink(destination)
            sink.write_chunk(first)
            sink.write_chunk(pd.DataFrame())
            sink.write_chunk(second)

            self.assertFalse(destination.exists())
            self.assertFalse(
                any(
                    isinstance(value, (pd.DataFrame, list))
                    for value in vars(sink).values()
                )
            )

            metadata = sink.finalize()
            restored = read_anomaly_csv(destination)

            self.assert_canonical_schema(restored)
            self.assertEqual(
                restored[MODULE_COL].tolist(),
                ["private-module-a", "private-module-b", "private-module-a"],
            )
            self.assertEqual(
                restored[LOCALTIME_COL].tolist(),
                [20241201000000, 20241201000005, 20241201000010],
            )
            self.assertEqual(restored[POWER_COL].tolist(), [1234.5, 2345.5, 3456.5])
            self.assertEqual(
                metadata.to_dict(),
                {
                    "schema_version": 1,
                    "mode": "streaming_csv",
                    "retention_policy": "all_rows",
                    "max_rows": None,
                    "matched_rows": 3,
                    "cached_rows": 3,
                    "dropped_rows": 0,
                    "truncated": False,
                    "peak_buffer_rows": 2,
                    "chunks_seen": 3,
                    "chunks_written": 2,
                },
            )

            serialized_metadata = json.dumps(metadata.to_dict(), sort_keys=True)
            self.assertNotIn(str(root), serialized_metadata)
            self.assertNotIn("private-module", serialized_metadata)
            self.assertNotIn("path", serialized_metadata.lower())
            self.assert_no_partial_files(root, destination)

    def test_bounded_mode_counts_all_matches_and_keeps_source_order_head(self) -> None:
        first = make_anomaly_frame(
            [
                (
                    "A",
                    20241201000000,
                    "2024-12-01 00:00:00",
                    10.0,
                    True,
                    False,
                    False,
                ),
                (
                    "A",
                    20241201000005,
                    "2024-12-01 00:00:05",
                    20.0,
                    True,
                    False,
                    False,
                ),
            ]
        )
        second = make_anomaly_frame(
            [
                (
                    "A",
                    20241201000010,
                    "2024-12-01 00:00:10",
                    30.0,
                    True,
                    False,
                    False,
                ),
                (
                    "A",
                    20241201000015,
                    "2024-12-01 00:00:15",
                    40.0,
                    True,
                    False,
                    False,
                ),
                (
                    "A",
                    20241201000020,
                    "2024-12-01 00:00:20",
                    50.0,
                    True,
                    False,
                    False,
                ),
            ]
        )
        third = make_anomaly_frame(
            [
                (
                    "A",
                    20241201000025,
                    "2024-12-01 00:00:25",
                    60.0,
                    True,
                    False,
                    False,
                ),
                (
                    "A",
                    20241201000030,
                    "2024-12-01 00:00:30",
                    70.0,
                    True,
                    False,
                    False,
                ),
                (
                    "A",
                    20241201000035,
                    "2024-12-01 00:00:35",
                    80.0,
                    True,
                    False,
                    False,
                ),
                (
                    "A",
                    20241201000040,
                    "2024-12-01 00:00:40",
                    90.0,
                    True,
                    False,
                    False,
                ),
            ]
        )

        with tempfile.TemporaryDirectory() as temp_dir:
            destination = Path(temp_dir) / "anomalies.csv"
            sink = StreamingAnomalyCsvSink(destination, max_rows=3)
            with mock.patch(
                "rtu_efficiency.normalize_anomaly_frame",
                wraps=normalize_anomaly_frame,
            ) as normalizer:
                sink.write_chunk(first)
                sink.write_chunk(second)
                sink.write_chunk(third)

            self.assertEqual(
                [len(call.args[0]) for call in normalizer.call_args_list],
                [2, 1],
            )

            metadata = sink.finalize()
            restored = read_anomaly_csv(destination)

            self.assertEqual(restored[POWER_COL].tolist(), [10.0, 20.0, 30.0])
            self.assertEqual(
                metadata.to_dict(),
                {
                    "schema_version": 1,
                    "mode": "bounded_streaming_csv",
                    "retention_policy": "source_order_head",
                    "max_rows": 3,
                    "matched_rows": 9,
                    "cached_rows": 3,
                    "dropped_rows": 6,
                    "truncated": True,
                    "peak_buffer_rows": 2,
                    "chunks_seen": 3,
                    "chunks_written": 2,
                },
            )
            self.assertEqual(
                metadata.matched_rows,
                metadata.cached_rows + metadata.dropped_rows,
            )
            self.assertLessEqual(metadata.cached_rows, metadata.max_rows)
            self.assertLessEqual(metadata.peak_buffer_rows, metadata.max_rows)
            self.assertEqual(metadata.total_rows, metadata.cached_rows)

    def test_all_anomaly_chunks_are_capped_without_growing_retained_memory(self) -> None:
        rows = [
            (
                "A",
                20241201000000 + index * 5,
                str(pd.Timestamp("2024-12-01 00:00:00") + pd.Timedelta(seconds=index * 5)),
                float(index),
                True,
                True,
                True,
            )
            for index in range(15)
        ]
        chunks = [make_anomaly_frame(rows[start : start + 5]) for start in (0, 5, 10)]

        with tempfile.TemporaryDirectory() as temp_dir:
            destination = Path(temp_dir) / "anomalies.csv"
            sink = StreamingAnomalyCsvSink(destination, max_rows=7)
            for chunk in chunks:
                sink.write_chunk(chunk)
            metadata = sink.finalize()
            restored = read_anomaly_csv(destination)

            self.assertEqual(
                {
                    "matched_rows": metadata.matched_rows,
                    "cached_rows": metadata.cached_rows,
                    "dropped_rows": metadata.dropped_rows,
                    "truncated": metadata.truncated,
                    "chunks_seen": metadata.chunks_seen,
                    "chunks_written": metadata.chunks_written,
                },
                {
                    "matched_rows": 15,
                    "cached_rows": 7,
                    "dropped_rows": 8,
                    "truncated": True,
                    "chunks_seen": 3,
                    "chunks_written": 2,
                },
            )
            self.assertLessEqual(metadata.peak_buffer_rows, 5)
            self.assertEqual(len(restored), 7)
            self.assertEqual(restored[POWER_COL].tolist(), [float(i) for i in range(7)])
            with destination.open(encoding="utf-8") as stream:
                self.assertEqual(sum(1 for _ in stream), 8)

    def test_max_rows_requires_positive_non_boolean_integer(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            destination = Path(temp_dir) / "anomalies.csv"
            for invalid in (0, -1, True, False, 1.0, "1"):
                with self.subTest(max_rows=invalid):
                    with self.assertRaisesRegex(ValueError, "positive integer"):
                        StreamingAnomalyCsvSink(destination, max_rows=invalid)

    def test_existing_destination_is_unchanged_until_atomic_finalize(self) -> None:
        frame = make_anomaly_frame(
            [
                (
                    "A",
                    20241201000000,
                    "2024-12-01 00:00:00",
                    10.0,
                    True,
                    False,
                    False,
                )
            ]
        )

        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            destination = root / "anomalies.csv"
            destination.write_text("existing destination", encoding="utf-8")
            sink = StreamingAnomalyCsvSink(destination, max_rows=1)
            sink.write_chunk(frame)

            self.assertEqual(
                destination.read_text(encoding="utf-8"),
                "existing destination",
            )

            sink.finalize()

            self.assertEqual(len(read_anomaly_csv(destination)), 1)
            self.assert_no_partial_files(root, destination)

    def test_context_failure_cleans_partial_and_preserves_destination(self) -> None:
        frame = make_anomaly_frame(
            [
                (
                    "A",
                    20241201000000,
                    "2024-12-01 00:00:00",
                    10.0,
                    True,
                    False,
                    False,
                )
            ]
        )

        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            destination = root / "anomalies.csv"
            destination.write_text("existing destination", encoding="utf-8")

            with self.assertRaisesRegex(RuntimeError, "scan failed"):
                with StreamingAnomalyCsvSink(destination) as sink:
                    sink.write_chunk(frame)
                    raise RuntimeError("scan failed")

            self.assertEqual(
                destination.read_text(encoding="utf-8"),
                "existing destination",
            )
            self.assert_no_partial_files(root, destination)
            with self.assertRaises(RuntimeError):
                sink.write_chunk(frame)
            with self.assertRaises(RuntimeError):
                sink.finalize()

    def test_invalid_write_aborts_and_removes_partial_file(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            destination = root / "anomalies.csv"
            sink = StreamingAnomalyCsvSink(destination)
            invalid = pd.DataFrame({MODULE_COL: ["A"]})

            with self.assertRaisesRegex(ValueError, "missing columns"):
                sink.write_chunk(invalid)

            self.assertFalse(destination.exists())
            self.assert_no_partial_files(root, destination)
            with self.assertRaises(RuntimeError):
                sink.write_chunk(pd.DataFrame())
            with self.assertRaises(RuntimeError):
                sink.finalize()

    def test_finalize_failure_cleans_partial_and_preserves_destination(self) -> None:
        frame = make_anomaly_frame(
            [
                (
                    "A",
                    20241201000000,
                    "2024-12-01 00:00:00",
                    10.0,
                    True,
                    False,
                    False,
                )
            ]
        )

        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            destination = root / "anomalies.csv"
            destination.write_text("existing destination", encoding="utf-8")
            sink = StreamingAnomalyCsvSink(destination)
            sink.write_chunk(frame)

            with mock.patch(
                "rtu_efficiency.os.replace",
                side_effect=OSError("replace failed"),
            ):
                with self.assertRaisesRegex(OSError, "replace failed"):
                    sink.finalize()

            self.assertEqual(
                destination.read_text(encoding="utf-8"),
                "existing destination",
            )
            self.assert_no_partial_files(root, destination)
            with self.assertRaises(RuntimeError):
                sink.finalize()

    def test_finalize_twice_and_write_after_finalize_are_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            destination = Path(temp_dir) / "anomalies.csv"
            sink = StreamingAnomalyCsvSink(destination, max_rows=1)
            sink.write_chunk(pd.DataFrame())
            sink.finalize()

            self.assertTrue(sink.finalized)
            with self.assertRaises(RuntimeError):
                sink.finalize()
            with self.assertRaises(RuntimeError):
                sink.write_chunk(pd.DataFrame())
            with self.assertRaises(RuntimeError):
                sink.abort()


if __name__ == "__main__":
    unittest.main()
