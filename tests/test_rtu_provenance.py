from __future__ import annotations

import hashlib
import json
import re
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

import rtu_eda
import rtu_provenance


ROOT = Path(__file__).resolve().parents[1]
SHA256_PATTERN = re.compile(r"^[0-9a-f]{64}$")


class ProvenanceBuilderTests(unittest.TestCase):
    def test_build_provenance_records_source_code_config_environment_and_utc(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            data = root / "private-telemetry.csv"
            generator = root / "generator.py"
            helper = root / "helper.py"
            data.write_bytes(b"header\nvalue\n")
            generator.write_text("print('generate')\n", encoding="utf-8")
            helper.write_text("VERSION = 1\n", encoding="utf-8")

            result = rtu_provenance.build_provenance(
                data_path=data,
                code_paths=(helper, generator),
                code_version="test-generator-v1",
                analysis_parameters={"seed": 42, "columns": ("a", "b")},
                runtime_packages={"missing_test_package": "definitely-not-installed-rtu-test"},
                repository_path=root,
                generated_at=datetime(
                    2026,
                    7,
                    14,
                    12,
                    34,
                    56,
                    tzinfo=timezone(timedelta(hours=9)),
                ),
                git_state={"available": True, "commit_sha": "a" * 40, "dirty": True},
            )

            self.assertEqual(
                set(result),
                {
                    "schema_version",
                    "generated_at_utc",
                    "git",
                    "source",
                    "generator",
                    "analysis_parameters",
                    "runtime",
                },
            )
            self.assertEqual(result["schema_version"], 1)
            self.assertEqual(result["generated_at_utc"], "2026-07-14T03:34:56Z")
            self.assertEqual(
                result["git"],
                {"available": True, "commit_sha": "a" * 40, "dirty": True},
            )
            self.assertEqual(
                result["source"],
                {
                    "file_name": data.name,
                    "size_bytes": data.stat().st_size,
                    "sha256": hashlib.sha256(data.read_bytes()).hexdigest(),
                },
            )
            self.assertEqual(result["generator"]["version"], "test-generator-v1")
            self.assertRegex(result["generator"]["code_sha256"], SHA256_PATTERN)
            self.assertEqual(
                [record["path"] for record in result["generator"]["files"]],
                ["generator.py", "helper.py"],
            )
            self.assertNotIn(str(root), json.dumps(result))
            self.assertEqual(
                result["analysis_parameters"],
                {"columns": ["a", "b"], "seed": 42},
            )
            self.assertRegex(result["runtime"]["python"], r"^\d+\.\d+\.\d+")
            self.assertIsNone(result["runtime"]["packages"]["missing_test_package"])

    def test_known_source_hash_is_reused_and_code_order_is_deterministic(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            data = root / "data.csv"
            code_a = root / "a.py"
            code_b = root / "b.py"
            data.write_bytes(b"private bytes")
            code_a.write_text("A = 1\n", encoding="utf-8")
            code_b.write_text("B = 2\n", encoding="utf-8")
            known_hash = hashlib.sha256(data.read_bytes()).hexdigest()
            fixed_time = datetime(2026, 7, 14, tzinfo=timezone.utc)
            git_state = {"available": False, "commit_sha": None, "dirty": None}
            real_hash = rtu_provenance.sha256_file
            hashed_paths: list[Path] = []

            def tracking_hash(path: str | Path, *, chunk_size: int = rtu_provenance.HASH_CHUNK_SIZE) -> str:
                hashed_paths.append(Path(path).resolve())
                return real_hash(path, chunk_size=chunk_size)

            with mock.patch.object(rtu_provenance, "sha256_file", side_effect=tracking_hash):
                first = rtu_provenance.build_provenance(
                    data_path=data,
                    code_paths=(code_b, code_a),
                    code_version="v1",
                    analysis_parameters={},
                    runtime_packages=(),
                    repository_path=root,
                    generated_at=fixed_time,
                    known_data_sha256=known_hash.upper(),
                    git_state=git_state,
                )
            second = rtu_provenance.build_provenance(
                data_path=data,
                code_paths=(code_a, code_b),
                code_version="v1",
                analysis_parameters={},
                runtime_packages=(),
                repository_path=root,
                generated_at=fixed_time,
                known_data_sha256=known_hash,
                git_state=git_state,
            )

            self.assertNotIn(data.resolve(), hashed_paths)
            self.assertEqual(set(hashed_paths), {code_a.resolve(), code_b.resolve()})
            self.assertEqual(first["source"]["sha256"], known_hash)
            self.assertEqual(first["generator"], second["generator"])

    def test_git_collection_degrades_to_explicit_unavailable_state(self) -> None:
        with mock.patch.object(rtu_provenance.subprocess, "run", side_effect=FileNotFoundError):
            self.assertEqual(
                rtu_provenance.collect_git_state("."),
                {"available": False, "commit_sha": None, "dirty": None},
            )

    def test_invalid_known_hash_and_naive_timestamp_are_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            data = root / "data.csv"
            code = root / "code.py"
            data.write_text("value\n", encoding="utf-8")
            code.write_text("VALUE = 1\n", encoding="utf-8")
            kwargs = {
                "data_path": data,
                "code_paths": (code,),
                "code_version": "v1",
                "analysis_parameters": {},
                "runtime_packages": (),
                "repository_path": root,
                "git_state": {"available": False, "commit_sha": None, "dirty": None},
            }

            with self.assertRaisesRegex(ValueError, "64-character"):
                rtu_provenance.build_provenance(**kwargs, known_data_sha256="bad")
            with self.assertRaisesRegex(ValueError, "timezone-aware"):
                rtu_provenance.build_provenance(
                    **kwargs,
                    known_data_sha256=hashlib.sha256(data.read_bytes()).hexdigest(),
                    generated_at=datetime(2026, 7, 14),
                )


class EdaProvenanceContractTests(unittest.TestCase):
    def test_analysis_parameters_expose_material_eda_choices(self) -> None:
        parameters = rtu_eda.build_eda_analysis_parameters()

        self.assertEqual(parameters["chunk_size_rows"], rtu_eda.CHUNKSIZE)
        self.assertEqual(parameters["required_columns"], rtu_eda.ALL_COLS)
        self.assertEqual(parameters["numeric_columns"], rtu_eda.NUMERIC_COLS)
        self.assertEqual(parameters["parse_dtypes"], rtu_eda.build_parse_dtypes())
        self.assertEqual(parameters["read_dtypes"], rtu_eda.build_read_dtypes())
        self.assertEqual(parameters["raw_reader_options"]["engine"], "python")
        self.assertFalse(parameters["raw_reader_options"]["skip_blank_lines"])
        self.assertEqual(parameters["raw_schema"]["schema_version"], 1)
        self.assertEqual(parameters["time_axes"]["calendar_grouping"], "localtime")
        self.assertEqual(parameters["sampling"]["method"], rtu_eda.SAMPLE_METHOD)
        self.assertTrue(parameters["sampling"]["chunk_boundary_invariant"])
        self.assertEqual(
            parameters["aggregation"]["hourly_phase_current_mean"],
            "sum/non_null_count",
        )

    def test_committed_eda_metadata_contains_complete_provenance(self) -> None:
        metadata_path = ROOT / "eda_outputs" / "eda_metadata.json"
        metadata_record = json.loads(metadata_path.read_text(encoding="utf-8"))
        provenance = metadata_record["provenance"]

        self.assertEqual(metadata_record["metadata_schema_version"], 2)
        self.assertEqual(provenance["schema_version"], 1)
        self.assertRegex(provenance["generated_at_utc"], r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")
        self.assertIsInstance(provenance["git"]["dirty"], bool)
        self.assertRegex(provenance["git"]["commit_sha"], r"^[0-9a-f]{40,64}$")
        self.assertEqual(provenance["source"]["file_name"], "rtu_data_full.csv")
        self.assertRegex(provenance["source"]["sha256"], SHA256_PATTERN)
        self.assertEqual(provenance["generator"]["version"], rtu_eda.EDA_GENERATOR_VERSION)
        self.assertRegex(provenance["generator"]["code_sha256"], SHA256_PATTERN)
        self.assertEqual(
            {record["path"] for record in provenance["generator"]["files"]},
            {"rtu_eda.py", "rtu_provenance.py", "rtu_schema.py"},
        )
        self.assertEqual(provenance["analysis_parameters"], rtu_eda.build_eda_analysis_parameters())
        self.assertEqual(
            set(provenance["runtime"]["packages"]),
            set(rtu_eda.RUNTIME_PACKAGES),
        )
        self.assertTrue(all(provenance["runtime"]["packages"].values()))


if __name__ == "__main__":
    unittest.main()
