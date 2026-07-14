from __future__ import annotations

import hashlib
import json
import tempfile
import unittest
from pathlib import Path

from rtu_cache import build_cache_manifest, cache_files_are_current


DOCUMENTED_SOURCE_SHA256 = "0141f850d2bf5598dbeada91182da66a89729e051f5c869135fa85c87ba042d8"


class CacheFingerprintTests(unittest.TestCase):
    def test_scanner_manifest_wires_pf_threshold(self) -> None:
        import rtu_efficiency_scan as scanner

        notebook_path = Path(__file__).resolve().parents[1] / "RTU_Power_Efficiency_Analysis.ipynb"
        notebook = json.loads(notebook_path.read_text(encoding="utf-8"))
        code = "\n".join(
            "".join(cell.get("source", []))
            for cell in notebook["cells"]
            if cell.get("cell_type") == "code"
        )
        analysis_config = scanner.build_analysis_config(scanner.DEFAULT_SCAN_CONFIG)

        self.assertEqual(
            analysis_config["thresholds"]["pf_low"],
            scanner.DEFAULT_SCAN_CONFIG.thresholds.pf_low,
        )
        self.assertIn("from rtu_efficiency_scan import", code)
        self.assertNotIn("build_cache_manifest(", code)

    def test_pf_threshold_change_invalidates_complete_cache(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            raw = root / "tiny_rtu.csv"
            raw.write_text("module(equipment),powerFactorR\n1(PM-3),84.5\n", encoding="utf-8")

            meta = root / "scan_metadata.json"
            required = [
                root / "window_15min.csv",
                root / "balanced_sample.csv",
                root / "row_level_anomalies.csv",
                root / "timestamp_anomalies.csv",
                meta,
            ]
            for path in required[:-1]:
                path.touch()

            base_config = {
                "pf_low_threshold": 85.0,
                "window_minutes": 15,
                "expected_interval_seconds": 5,
            }
            manifest_85 = build_cache_manifest(
                data_path=raw,
                analysis_config=base_config,
                required_cache_files=required,
                cache_schema_version=4,
                cache_code_version="test-code-v1",
                documented_source_sha256=DOCUMENTED_SOURCE_SHA256,
            )
            meta.write_text(
                json.dumps({"cache_fingerprint": manifest_85["cache_fingerprint"]}),
                encoding="utf-8",
            )

            self.assertEqual(
                manifest_85["raw_file_identity"]["sha256"],
                hashlib.sha256(raw.read_bytes()).hexdigest(),
            )
            self.assertTrue(
                cache_files_are_current(
                    meta_path=meta,
                    required_cache_files=required,
                    expected_manifest=manifest_85,
                )
            )

            changed_config = {**base_config, "pf_low_threshold": 84.0}
            manifest_84 = build_cache_manifest(
                data_path=raw,
                analysis_config=changed_config,
                required_cache_files=required,
                cache_schema_version=4,
                cache_code_version="test-code-v1",
                documented_source_sha256=DOCUMENTED_SOURCE_SHA256,
            )

            self.assertNotEqual(
                manifest_85["cache_fingerprint"],
                manifest_84["cache_fingerprint"],
            )
            self.assertFalse(
                cache_files_are_current(
                    meta_path=meta,
                    required_cache_files=required,
                    expected_manifest=manifest_84,
                )
            )


if __name__ == "__main__":
    unittest.main()
