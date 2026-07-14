from __future__ import annotations

import csv
import io
import json
import math
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import pandas as pd

import rtu_efficiency_scan
from rtu_schema import (
    DEFAULT_PREFLIGHT_ROWS,
    RTU_COLUMNS,
    RTU_SCHEMA_FINGERPRINT,
    RTU_SCHEMA_VERSION,
    RtuSchemaError,
    build_pandas_parse_dtypes,
    build_pandas_read_csv_options,
    build_pandas_read_dtypes,
    preflight_rtu_csv,
    preflight_rtu_csv_stream,
    rtu_schema_contract,
    validate_and_normalize_rtu_frame,
)


def valid_row(*, module: str = "PRIVATE-EQUIPMENT-A") -> list[str]:
    values = {
        "module(equipment)": module,
        "timestamp": "1733011200000",
        "localtime": "20241201000000",
        "operation": "1",
        "voltageR": "230",
        "voltageS": "231",
        "voltageT": "229",
        "voltageRS": "398",
        "voltageST": "400",
        "voltageTR": "399",
        "currentR": "10",
        "currentS": "11",
        "currentT": "9",
        "activePower": "3000",
        "powerFactorR": "95",
        "powerFactorS": "95",
        "powerFactorT": "95",
        "reactivePowerLagging": "500",
        "accumActiveEnergy": "1000",
    }
    return [values[column] for column in RTU_COLUMNS]


def csv_bytes(header: tuple[str, ...] | list[str], rows: list[list[str]]) -> bytes:
    stream = io.StringIO(newline="")
    writer = csv.writer(stream, lineterminator="\n")
    writer.writerow(header)
    writer.writerows(rows)
    return stream.getvalue().encode("utf-8")


class RtuSchemaContractTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.source = self.root / "rtu_data_full.csv"

    def tearDown(self) -> None:
        self.temporary.cleanup()

    def write(self, header: tuple[str, ...] | list[str], rows: list[list[str]]) -> None:
        self.source.write_bytes(csv_bytes(header, rows))

    def test_contract_fingerprint_dtypes_path_and_stream_are_deterministic(self) -> None:
        self.write(RTU_COLUMNS, [valid_row(), valid_row(module="PRIVATE-EQUIPMENT-B")])

        report = preflight_rtu_csv(self.source)
        stream_report = preflight_rtu_csv_stream(io.BytesIO(self.source.read_bytes()))
        contract = rtu_schema_contract()

        self.assertEqual(report.schema_version, RTU_SCHEMA_VERSION)
        self.assertEqual(report.schema_fingerprint, RTU_SCHEMA_FINGERPRINT)
        self.assertEqual(report.columns, RTU_COLUMNS)
        self.assertEqual(report.sampled_rows, 2)
        self.assertEqual(stream_report.schema_fingerprint, report.schema_fingerprint)
        self.assertIsNone(stream_report.file_size_bytes)
        self.assertEqual(contract["columns"], list(RTU_COLUMNS))
        self.assertEqual(contract["schema_fingerprint"], RTU_SCHEMA_FINGERPRINT)
        self.assertEqual(contract["preflight_rows"], DEFAULT_PREFLIGHT_ROWS)
        self.assertEqual(
            contract["later_rows"],
            "wide_parse_validate_then_normalize_each_chunk",
        )
        self.assertEqual(
            json.dumps(contract, ensure_ascii=False, sort_keys=True),
            json.dumps(rtu_schema_contract(), ensure_ascii=False, sort_keys=True),
        )

        eda_dtypes = build_pandas_read_dtypes(
            module_dtype="category",
            float_dtype="float64",
        )
        scan_dtypes = build_pandas_read_dtypes(
            module_dtype="string",
            float_dtype="float32",
        )
        self.assertEqual(eda_dtypes["module(equipment)"], "category")
        self.assertEqual(scan_dtypes["module(equipment)"], "string")
        self.assertEqual(eda_dtypes["activePower"], "float64")
        self.assertEqual(scan_dtypes["activePower"], "float32")
        self.assertEqual(scan_dtypes["operation"], "int8")
        parse_dtypes = build_pandas_parse_dtypes()
        self.assertEqual(parse_dtypes["operation"], "string")
        self.assertEqual(parse_dtypes["timestamp"], "string")
        self.assertEqual(parse_dtypes["activePower"], "float64")
        reader_options = build_pandas_read_csv_options()
        self.assertEqual(reader_options["engine"], "python")
        self.assertFalse(reader_options["keep_default_na"])
        self.assertFalse(reader_options["skip_blank_lines"])
        self.assertEqual(reader_options["on_bad_lines"], "error")
        self.assertIn("activePower", reader_options["na_values"])

    def test_missing_extra_reordered_duplicate_and_trailing_header_are_rejected(self) -> None:
        variants = {
            "missing": list(RTU_COLUMNS[:-1]),
            "extra": [*RTU_COLUMNS, "unexpected"],
            "reordered": [RTU_COLUMNS[1], RTU_COLUMNS[0], *RTU_COLUMNS[2:]],
            "duplicate": [RTU_COLUMNS[0], RTU_COLUMNS[0], *RTU_COLUMNS[2:]],
            "trailing": [*RTU_COLUMNS, ""],
        }
        for label, header in variants.items():
            with self.subTest(label=label):
                row = valid_row()
                if len(header) > len(row):
                    row = [*row, "1"]
                elif len(header) < len(row):
                    row = row[: len(header)]
                self.write(header, [row])
                with self.assertRaises(RtuSchemaError):
                    preflight_rtu_csv(self.source)

    def test_logical_type_calendar_range_and_privacy_errors_fail_closed(self) -> None:
        invalid = {
            "timestamp": "TOP-SECRET-TIMESTAMP",
            "localtime": "20250230000000",
            "operation": "128",
            "accumActiveEnergy": "1.5",
            "activePower": "inf",
            "currentR": "TOP-SECRET-CURRENT",
            "module(equipment)": "   ",
        }
        for column, token in invalid.items():
            with self.subTest(column=column):
                row = valid_row(module="PRIVATE-EQUIPMENT-NEVER-LOG")
                row[RTU_COLUMNS.index(column)] = token
                self.write(RTU_COLUMNS, [row])
                with self.assertRaises(RtuSchemaError) as caught:
                    preflight_rtu_csv(self.source)
                message = str(caught.exception)
                self.assertIn(column, message)
                self.assertNotIn("PRIVATE-EQUIPMENT-NEVER-LOG", message)
                if token.strip():
                    self.assertNotIn(token.strip(), message)

    def test_nullable_float_tokens_pass_but_nonfinite_values_do_not(self) -> None:
        for token in ("", "NA", "NaN", "null"):
            with self.subTest(token=token):
                row = valid_row()
                row[RTU_COLUMNS.index("activePower")] = token
                self.write(RTU_COLUMNS, [row])
                self.assertEqual(preflight_rtu_csv(self.source).sampled_rows, 1)

        for token in ("inf", "-inf", str(math.inf)):
            with self.subTest(token=token):
                row = valid_row()
                row[RTU_COLUMNS.index("activePower")] = token
                self.write(RTU_COLUMNS, [row])
                with self.assertRaisesRegex(RtuSchemaError, "not finite"):
                    preflight_rtu_csv(self.source)

        row = valid_row()
        row[RTU_COLUMNS.index("activePower")] = " NA "
        self.write(RTU_COLUMNS, [row])
        with self.assertRaisesRegex(RtuSchemaError, "not numeric"):
            preflight_rtu_csv(self.source)

    def test_exact_integer_float_and_localtime_boundaries(self) -> None:
        passing = {
            "timestamp": (str(-(2**63)), str(2**63 - 1)),
            "operation": ("-128", "127"),
            "accumActiveEnergy": (str(-(2**63)), str(2**63 - 1)),
            "activePower": ("-3.4028234663852886e38", "3.4028234663852886e38"),
            "localtime": ("20000229000000",),
        }
        for column, tokens in passing.items():
            for token in tokens:
                with self.subTest(column=column, token=token, expected="pass"):
                    row = valid_row()
                    row[RTU_COLUMNS.index(column)] = token
                    self.write(RTU_COLUMNS, [row])
                    self.assertEqual(preflight_rtu_csv(self.source).sampled_rows, 1)

        failing = {
            "timestamp": (str(-(2**63) - 1), str(2**63)),
            "operation": ("-129", "128"),
            "accumActiveEnergy": (str(-(2**63) - 1), str(2**63)),
            "activePower": ("3.5e38", "1e400"),
            "localtime": ("00010101000000", "19000229000000"),
        }
        for column, tokens in failing.items():
            for token in tokens:
                with self.subTest(column=column, token=token, expected="fail"):
                    row = valid_row()
                    row[RTU_COLUMNS.index(column)] = token
                    self.write(RTU_COLUMNS, [row])
                    with self.assertRaises(RtuSchemaError):
                        preflight_rtu_csv(self.source)

    def test_bounded_probe_and_full_chunk_validation_form_two_stage_contract(self) -> None:
        invalid_cases = {
            "operation": "128",
            "timestamp": "9223372036854775808",
            "activePower": "1e100",
            "localtime": "20250230000000",
        }
        for column, token in invalid_cases.items():
            with self.subTest(column=column):
                late_bad_row = valid_row(module="PRIVATE-EQUIPMENT-NEVER-LOG")
                late_bad_row[RTU_COLUMNS.index(column)] = token
                self.write(RTU_COLUMNS, [valid_row(), late_bad_row])

                report = preflight_rtu_csv(self.source, sample_rows=1)
                self.assertEqual(report.sampled_rows, 1)
                raw = pd.read_csv(self.source, **build_pandas_read_csv_options())
                with self.assertRaises(RtuSchemaError) as caught:
                    validate_and_normalize_rtu_frame(
                        raw,
                        module_dtype="string",
                        float_dtype="float32",
                        source_name=self.source.name,
                    )
                message = str(caught.exception)
                self.assertIn(column, message)
                self.assertNotIn(token, message)
                self.assertNotIn("PRIVATE-EQUIPMENT-NEVER-LOG", message)

    def test_full_chunk_validation_normalizes_without_silent_narrowing(self) -> None:
        row = valid_row()
        row[RTU_COLUMNS.index("activePower")] = ""
        self.write(RTU_COLUMNS, [row, valid_row(module="PRIVATE-EQUIPMENT-B")])
        raw = pd.read_csv(self.source, **build_pandas_read_csv_options())

        normalized = validate_and_normalize_rtu_frame(
            raw,
            module_dtype="category",
            float_dtype="float32",
            source_name=self.source.name,
            row_offset=10,
        )

        self.assertEqual(str(normalized["module(equipment)"].dtype), "category")
        self.assertEqual(str(normalized["timestamp"].dtype), "int64")
        self.assertEqual(str(normalized["operation"].dtype), "int8")
        self.assertEqual(str(normalized["activePower"].dtype), "float32")
        self.assertTrue(pd.isna(normalized.loc[0, "activePower"]))

    def test_late_schema_failure_does_not_promote_scanner_artifacts(self) -> None:
        scenarios = {
            "range": (
                [*([valid_row()] * DEFAULT_PREFLIGHT_ROWS), valid_row()],
                "operation",
            ),
            "extra-field-at-chunk-boundary": (
                [*([valid_row()] * DEFAULT_PREFLIGHT_ROWS), [*valid_row(), "SECRET-EXTRA"]],
                "parser",
            ),
        }
        scenarios["range"][0][-1][RTU_COLUMNS.index("operation")] = "128"
        config = rtu_efficiency_scan.ScanConfig(
            chunksize=1_024,
            sample_per_chunk=10,
            sample_per_module=10,
            anomaly_cache_max_rows=10,
        )

        for label, (rows, expected_fragment) in scenarios.items():
            with self.subTest(label=label):
                self.write(RTU_COLUMNS, rows)
                paths = rtu_efficiency_scan.ScanPaths(
                    data_path=self.source,
                    output_dir=self.root / f"late-outputs-{label}",
                )
                with self.assertRaises(RtuSchemaError) as caught:
                    rtu_efficiency_scan.load_or_scan(paths, config=config)

                message = str(caught.exception)
                self.assertIn(expected_fragment, message)
                self.assertNotIn("128", message)
                self.assertNotIn("SECRET-EXTRA", message)
                committed = [
                    path
                    for path in paths.output_dir.glob("*")
                    if path.suffix in {".csv", ".json"}
                ]
                self.assertEqual(committed, [])

    def test_scanner_rejects_schema_before_manifest_hash_or_cache_commit(self) -> None:
        self.write([*RTU_COLUMNS, "unexpected"], [[*valid_row(), "1"]])
        paths = rtu_efficiency_scan.ScanPaths(
            data_path=self.source,
            output_dir=self.root / "outputs",
        )
        with mock.patch.object(
            rtu_efficiency_scan,
            "expected_cache_manifest",
            side_effect=AssertionError("manifest/hash should not run"),
        ) as manifest:
            with self.assertRaises(RtuSchemaError):
                rtu_efficiency_scan.load_or_scan(paths)
        manifest.assert_not_called()
        self.assertEqual(list(paths.output_dir.glob("*.csv")), [])
        self.assertEqual(list(paths.output_dir.glob("*.json")), [])

    def test_invalid_probe_size_and_empty_sources_are_rejected(self) -> None:
        self.write(RTU_COLUMNS, [valid_row()])
        for value in (0, -1, True, 1.5):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    preflight_rtu_csv(self.source, sample_rows=value)  # type: ignore[arg-type]

        for payload in (b"", csv_bytes(RTU_COLUMNS, [])):
            with self.subTest(payload=payload):
                self.source.write_bytes(payload)
                with self.assertRaises(RtuSchemaError):
                    preflight_rtu_csv(self.source)


if __name__ == "__main__":
    unittest.main()
