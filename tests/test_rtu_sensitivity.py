from __future__ import annotations

import dataclasses
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import numpy as np
import pandas as pd

import rtu_efficiency_analysis as analysis
import rtu_sensitivity as sensitivity
from rtu_efficiency_scan import MODULE_COL


PROJECT_ROOT = Path(__file__).resolve().parents[1]
RAW_MODULE_NAMES = (
    "PRIVATE-CHILLER-Z",
    "PRIVATE-AHU-A",
    "PRIVATE-PUMP-M",
)


def artifact_record(path: Path, *, include_rows: bool = True) -> dict[str, object]:
    payload = path.read_bytes()
    record: dict[str, object] = {
        "path": path.name,
        "bytes": len(payload),
        "sha256": hashlib.sha256(payload).hexdigest(),
    }
    if include_rows:
        line_count = payload.count(b"\n")
        if payload and not payload.endswith(b"\n"):
            line_count += 1
        record["rows"] = max(line_count - 1, 0)
    return record


def make_scored_windows() -> pd.DataFrame:
    """Build deterministic canonical scored rows with private equipment keys."""

    rng = np.random.default_rng(20260714)
    rows: list[dict[str, object]] = []
    start = pd.Timestamp("2025-01-01 00:00:00")
    weights = np.array(
        [weight for _, weight in sensitivity.DEFAULT_COMPONENT_WEIGHTS],
        dtype="float64",
    )
    for module_index, module in enumerate(RAW_MODULE_NAMES):
        for offset in range(24):
            components = np.clip(
                rng.uniform(0.05, 5.75, len(sensitivity.COMPONENT_COLUMNS))
                + module_index * np.linspace(0.03, 0.11, len(weights))
                + offset * np.linspace(0.0001, 0.0008, len(weights)),
                0.0,
                6.0,
            )
            row: dict[str, object] = {
                MODULE_COL: module,
                "window_start": start
                + pd.Timedelta(days=module_index, minutes=15 * offset),
            }
            row.update(
                {
                    component: float(value)
                    for component, value in zip(
                        sensitivity.COMPONENT_COLUMNS, components, strict=True
                    )
                }
            )
            row["diagnostic_risk_score"] = float(components @ weights)
            rows.append(row)

    frame = pd.DataFrame(rows)
    scores = frame["diagnostic_risk_score"].to_numpy(dtype="float64")
    watch_threshold = float(
        np.quantile(scores, analysis.DEFAULT_ANALYSIS_CONFIG.risk_watch_quantile)
    )
    high_threshold = float(
        np.quantile(scores, analysis.DEFAULT_ANALYSIS_CONFIG.risk_high_quantile)
    )
    frame["watch_flag"] = scores >= watch_threshold
    frame["high_risk_flag"] = scores >= high_threshold
    return frame.loc[:, list(sensitivity.REQUIRED_INPUT_COLUMNS)]


def write_fixture(
    root: Path,
    *,
    frame: pd.DataFrame | None = None,
    output_name: str = "sensitivity",
) -> tuple[sensitivity.SensitivityPaths, pd.DataFrame]:
    input_dir = root / "analysis"
    input_dir.mkdir(parents=True, exist_ok=True)
    scored_path = input_dir / "scored_15min_windows.csv"
    metadata_path = input_dir / analysis.ANALYSIS_METADATA_NAME
    scored = make_scored_windows() if frame is None else frame.copy()
    scored.to_csv(scored_path, index=False)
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
            "mode": "native_unconfirmed",
            "power_unit": None,
            "energy_unit": None,
        },
        "source": {
            "file_name": "private_rtu_source.csv",
            "size_bytes": 123456,
            "sha256": "a" * 64,
        },
        "artifacts": {
            scored_path.name: artifact_record(scored_path),
        },
    }
    metadata_path.write_text(
        json.dumps(metadata, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    return (
        sensitivity.SensitivityPaths(
            scored_windows_path=scored_path,
            analysis_metadata_path=metadata_path,
            output_dir=root / output_name,
        ),
        scored,
    )


def rewrite_scored_fixture(
    paths: sensitivity.SensitivityPaths,
    frame: pd.DataFrame,
) -> None:
    frame.to_csv(paths.scored_windows_path, index=False)
    metadata = json.loads(paths.analysis_metadata_path.read_text(encoding="utf-8"))
    metadata["artifacts"][paths.scored_windows_path.name] = artifact_record(
        paths.scored_windows_path
    )
    paths.analysis_metadata_path.write_text(
        json.dumps(metadata, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )


def output_hashes(output_dir: Path) -> dict[str, str]:
    names = [filename for filename, _ in sensitivity.EXPORT_TABLES]
    names.append(sensitivity.SENSITIVITY_REPORT_NAME)
    return {
        name: hashlib.sha256((output_dir / name).read_bytes()).hexdigest()
        for name in names
    }


class SensitivitySyntheticTests(unittest.TestCase):
    def test_config_validation_fails_closed(self) -> None:
        baseline = sensitivity.DEFAULT_SENSITIVITY_CONFIG
        invalid_changes: tuple[tuple[str, dict[str, object]], ...] = (
            ("top_k type", {"top_k": True}),
            ("top_k range", {"top_k": 0}),
            ("tail quantile", {"equipment_tail_quantile": 1.01}),
            ("empty decision grid", {"decision_quantiles": ()}),
            (
                "missing canonical decision",
                {"decision_quantiles": ((0.80, 0.90),)},
            ),
            (
                "duplicate decisions",
                {
                    "decision_quantiles": (
                        (0.95, 0.99),
                        (0.95, 0.99),
                    )
                },
            ),
            ("empty weight grid", {"weight_multipliers": ()}),
            ("nonfinite multiplier", {"weight_multipliers": (0.75, np.nan)}),
            ("identity multiplier", {"weight_multipliers": (0.75, 1.0)}),
            ("duplicate multiplier", {"weight_multipliers": (0.75, 0.75)}),
            ("stress flag type", {"include_equal_weight_stress": 1}),
            (
                "component order",
                {"component_weights": tuple(reversed(baseline.component_weights))},
            ),
            (
                "component sum",
                {
                    "component_weights": (
                        (sensitivity.COMPONENT_COLUMNS[0], 0.21),
                        *baseline.component_weights[1:],
                    )
                },
            ),
            ("reversed clip", {"component_clip_min": 7.0}),
            ("noncanonical clip", {"component_clip_max": 5.0}),
            ("nonpositive tolerance", {"baseline_score_atol": 0.0}),
            ("excessive tolerance", {"baseline_score_atol": 1e-9}),
        )
        for label, changes in invalid_changes:
            with self.subTest(label=label):
                with self.assertRaises(ValueError):
                    dataclasses.replace(baseline, **changes)

    def test_input_hash_metadata_schema_and_required_columns_fail_closed(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            paths, _ = write_fixture(Path(temp_dir))
            paths.scored_windows_path.write_bytes(
                paths.scored_windows_path.read_bytes() + b"\n"
            )
            with self.assertRaisesRegex(ValueError, "differs from analysis metadata"):
                sensitivity.load_sensitivity_input(paths)

        with tempfile.TemporaryDirectory() as temp_dir:
            paths, _ = write_fixture(Path(temp_dir))
            metadata = json.loads(
                paths.analysis_metadata_path.read_text(encoding="utf-8")
            )
            metadata["schema_version"] = 2
            paths.analysis_metadata_path.write_text(
                json.dumps(metadata), encoding="utf-8"
            )
            with self.assertRaisesRegex(ValueError, "metadata schema must be v1"):
                sensitivity.load_sensitivity_input(paths)

        with tempfile.TemporaryDirectory() as temp_dir:
            paths, _ = write_fixture(Path(temp_dir))
            metadata = json.loads(
                paths.analysis_metadata_path.read_text(encoding="utf-8")
            )
            metadata["generator"]["sha256"] = "0" * 64
            paths.analysis_metadata_path.write_text(
                json.dumps(metadata), encoding="utf-8"
            )
            with self.assertRaisesRegex(ValueError, "generator identity differs"):
                sensitivity.load_sensitivity_input(paths)

        with tempfile.TemporaryDirectory() as temp_dir:
            paths, _ = write_fixture(Path(temp_dir))
            metadata = json.loads(
                paths.analysis_metadata_path.read_text(encoding="utf-8")
            )
            metadata["analysis_config"]["component_clip_max"] = 5.0
            paths.analysis_metadata_path.write_text(
                json.dumps(metadata), encoding="utf-8"
            )
            with self.assertRaisesRegex(ValueError, "clip bounds differ"):
                sensitivity.load_sensitivity_input(paths)

        with tempfile.TemporaryDirectory() as temp_dir:
            paths, frame = write_fixture(Path(temp_dir))
            rewrite_scored_fixture(paths, frame.drop(columns=["pf_z"]))
            with self.assertRaisesRegex(ValueError, "missing required columns"):
                sensitivity.load_sensitivity_input(paths)

    def test_input_nonfinite_duplicate_score_and_flag_validation_fail_closed(self) -> None:
        def nonfinite(frame: pd.DataFrame) -> pd.DataFrame:
            frame.loc[0, "reactive_z"] = np.inf
            return frame

        def duplicate(frame: pd.DataFrame) -> pd.DataFrame:
            frame.loc[1, MODULE_COL] = frame.loc[0, MODULE_COL]
            frame.loc[1, "window_start"] = frame.loc[0, "window_start"]
            return frame

        def wrong_score(frame: pd.DataFrame) -> pd.DataFrame:
            frame.loc[0, "diagnostic_risk_score"] += 0.01
            return frame

        def malformed_flag(frame: pd.DataFrame) -> pd.DataFrame:
            frame["watch_flag"] = frame["watch_flag"].astype(object)
            frame.loc[0, "watch_flag"] = "yes"
            return frame

        def wrong_watch_flag(frame: pd.DataFrame) -> pd.DataFrame:
            frame.loc[0, "watch_flag"] = not bool(frame.loc[0, "watch_flag"])
            return frame

        def wrong_high_flag(frame: pd.DataFrame) -> pd.DataFrame:
            frame.loc[0, "high_risk_flag"] = not bool(
                frame.loc[0, "high_risk_flag"]
            )
            return frame

        cases = (
            ("nonfinite", nonfinite, "components must be finite"),
            ("duplicate", duplicate, "keys must be unique"),
            ("score", wrong_score, "baseline risk score differs"),
            ("flag grammar", malformed_flag, "must contain only booleans"),
            ("watch flag", wrong_watch_flag, "watch flags differ"),
            ("high flag", wrong_high_flag, "high-risk flags differ"),
        )
        for label, mutate, message in cases:
            with self.subTest(label=label):
                with tempfile.TemporaryDirectory() as temp_dir:
                    paths, frame = write_fixture(Path(temp_dir))
                    rewrite_scored_fixture(paths, mutate(frame.copy()))
                    with self.assertRaisesRegex(ValueError, message):
                        sensitivity.load_sensitivity_input(paths)

    def test_default_eighteen_weight_and_three_decision_scenarios(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            paths, _ = write_fixture(Path(temp_dir))
            result = sensitivity.run_sensitivity(paths)

            weights = result.weight_scenario_summary
            decisions = result.decision_threshold_summary
            self.assertEqual(len(weights), 18)
            self.assertEqual(len(decisions), 3)
            self.assertEqual(
                weights["scenario_type"].value_counts().to_dict(),
                {"local_weight": 16, "baseline": 1, "structural_stress": 1},
            )
            local = weights.loc[weights["scenario_type"] == "local_weight"]
            self.assertEqual(
                set(local["changed_component"]),
                set(sensitivity.COMPONENT_COLUMNS),
            )
            for component in sensitivity.COMPONENT_COLUMNS:
                component_rows = local.loc[local["changed_component"] == component]
                self.assertEqual(
                    set(component_rows["weight_multiplier"].astype(float)),
                    {0.75, 1.25},
                )
            weight_columns = [
                f"weight_{component}" for component in sensitivity.COMPONENT_COLUMNS
            ]
            np.testing.assert_allclose(
                weights.loc[:, weight_columns].sum(axis=1).to_numpy(),
                np.ones(len(weights)),
                rtol=0,
                atol=1e-12,
            )
            baseline = weights.loc[weights["scenario_id"] == "baseline"].iloc[0]
            self.assertEqual(int(baseline["top_k_overlap_count"]), 50)
            self.assertEqual(float(baseline["top_k_jaccard_vs_baseline"]), 1.0)
            self.assertEqual(float(baseline["window_spearman_vs_baseline"]), 1.0)
            self.assertTrue(
                (decisions["watch_quantile"] <= decisions["high_quantile"]).all()
            )
            self.assertTrue((decisions["watch_count"] >= decisions["high_count"]).all())
            self.assertTrue(
                (decisions["watch_threshold"] <= decisions["high_threshold"]).all()
            )
            self.assertEqual(decisions["scenario_id"].nunique(), 3)
            self.assertTrue(
                weights["top_k_jaccard_vs_baseline"].between(0, 1).all()
            )
            self.assertTrue(
                weights["top_1pct_jaccard_vs_baseline"].between(0, 1).all()
            )
            self.assertTrue(
                np.isfinite(
                    weights.select_dtypes("number").to_numpy(dtype="float64")
                ).all()
            )
            sensitivity.validate_sensitivity(result)

    def test_report_renders_custom_multiplier_and_effective_top_k(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            paths, _ = write_fixture(Path(temp_dir))
            config = dataclasses.replace(
                sensitivity.DEFAULT_SENSITIVITY_CONFIG,
                top_k=7,
                weight_multipliers=(0.5, 1.5),
            )
            result = sensitivity.run_sensitivity(paths, config)
            self.assertIn("0.5×/1.5×", result.report_markdown)
            self.assertIn("top-7", result.report_markdown)
            self.assertNotIn("0.75×/1.25×", result.report_markdown)
            self.assertNotIn("top-50", result.report_markdown)

    def test_exports_use_aliases_and_exclude_raw_names_and_window_times(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            paths, frame = write_fixture(Path(temp_dir))
            result = sensitivity.run_sensitivity(paths)
            aliases = {"EQ-01", "EQ-02", "EQ-03"}
            self.assertEqual(
                set(result.equipment_rank_stability["equipment_alias"]), aliases
            )
            self.assertEqual(
                set(result.equipment_scenario_ranks["equipment_alias"]), aliases
            )
            for exported in result.export_tables().values():
                self.assertNotIn(MODULE_COL, exported.columns)
                self.assertNotIn("window_start", exported.columns)

            timestamp_tokens = {
                pd.Timestamp(value).strftime("%Y-%m-%d %H:%M:%S")
                for value in frame["window_start"]
            }
            for filename in output_hashes(paths.output_dir):
                text = (paths.output_dir / filename).read_text(encoding="utf-8")
                for raw_name in RAW_MODULE_NAMES:
                    self.assertNotIn(raw_name, text)
                for timestamp in timestamp_tokens:
                    self.assertNotIn(timestamp, text)
            self.assertNotIn("2025-", result.report_markdown)

            metadata = json.loads(paths.metadata_path.read_text(encoding="utf-8"))
            self.assertEqual(
                metadata["privacy"]["alias_scope"],
                "output-local pseudonymization",
            )
            self.assertFalse(metadata["privacy"]["anonymous_or_linkage_safe"])
            self.assertFalse(metadata["privacy"]["exports_raw_equipment_names"])
            self.assertFalse(metadata["privacy"]["exports_window_timestamps"])
            self.assertTrue(metadata["privacy"]["repository_context_linkability"])
            self.assertFalse(metadata["privacy"]["public_release_safe"])
            self.assertEqual(metadata["privacy"]["equipment_alias_count"], 3)
            self.assertIn("익명화가 아니라", result.report_markdown)
            self.assertIn("저장소 문맥에서는 역연결 가능", result.report_markdown)
            self.assertIn("공개 배포용으로 승인되지 않았다", result.report_markdown)
            serialized = json.dumps(metadata, ensure_ascii=False, sort_keys=True)
            for raw_name in RAW_MODULE_NAMES:
                self.assertNotIn(raw_name, serialized)

    def test_input_row_permutation_does_not_change_export_hashes(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            frame = make_scored_windows()
            first_paths, _ = write_fixture(
                root / "first", frame=frame, output_name="outputs"
            )
            second_paths, _ = write_fixture(
                root / "second",
                frame=frame.sample(frac=1.0, random_state=37).reset_index(drop=True),
                output_name="outputs",
            )
            sensitivity.run_sensitivity(first_paths)
            sensitivity.run_sensitivity(second_paths)
            self.assertEqual(
                output_hashes(first_paths.output_dir),
                output_hashes(second_paths.output_dir),
            )

    def test_shared_analysis_lock_is_used_for_input_snapshot(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            paths, _ = write_fixture(Path(temp_dir))
            real_flock = sensitivity.fcntl.flock
            with mock.patch.object(
                sensitivity.fcntl,
                "flock",
                wraps=real_flock,
            ) as flock:
                loaded = sensitivity.load_sensitivity_input(paths)
            self.assertEqual(len(loaded.frame), 72)
            operations = [call.args[1] for call in flock.call_args_list]
            self.assertEqual(operations[0], sensitivity.fcntl.LOCK_SH)
            self.assertEqual(operations[-1], sensitivity.fcntl.LOCK_UN)
            self.assertNotIn(sensitivity.fcntl.LOCK_EX, operations)
            self.assertTrue(
                (paths.analysis_metadata_path.parent / analysis.ANALYSIS_LOCK_NAME).is_file()
            )

    def test_stale_result_cannot_commit_after_a_new_analysis_generation(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            paths, _ = write_fixture(Path(temp_dir))
            stale_result = sensitivity.run_sensitivity(paths)
            artifact_hashes_before = output_hashes(paths.output_dir)
            marker_before = paths.metadata_path.read_bytes()

            current_analysis = json.loads(
                paths.analysis_metadata_path.read_text(encoding="utf-8")
            )
            current_analysis["generation_nonce"] = 2
            paths.analysis_metadata_path.write_text(
                json.dumps(current_analysis, sort_keys=True) + "\n",
                encoding="utf-8",
            )

            with self.assertRaisesRegex(
                RuntimeError, "analysis metadata changed"
            ):
                sensitivity.export_sensitivity(stale_result, paths)
            self.assertEqual(artifact_hashes_before, output_hashes(paths.output_dir))
            self.assertEqual(marker_before, paths.metadata_path.read_bytes())

    def test_mutated_result_cannot_replace_committed_generation(self) -> None:
        def mutate_overlap_count(result: sensitivity.SensitivityResult) -> None:
            row_index = result.weight_scenario_summary.index[1]
            column = "top_k_overlap_count"
            original = int(result.weight_scenario_summary.at[row_index, column])
            replacement = original - 1 if original > 0 else original + 1
            result.weight_scenario_summary.at[row_index, column] = replacement

        def swap_in_range_spearman(result: sensitivity.SensitivityResult) -> None:
            frame = result.weight_scenario_summary
            local = frame.loc[frame["scenario_type"] == "local_weight"]
            column = "window_spearman_vs_baseline"
            distinct_pair: tuple[int, int] | None = None
            for left in local.index:
                for right in local.index:
                    if float(frame.at[left, column]) != float(frame.at[right, column]):
                        distinct_pair = (int(left), int(right))
                        break
                if distinct_pair is not None:
                    break
            self.assertIsNotNone(distinct_pair)
            assert distinct_pair is not None
            left, right = distinct_pair
            left_value = float(frame.at[left, column])
            right_value = float(frame.at[right, column])
            frame.at[left, column] = right_value
            frame.at[right, column] = left_value

        def mutate_nested_provenance(result: sensitivity.SensitivityResult) -> None:
            runtime = result.provenance["runtime"]
            self.assertIsInstance(runtime, dict)
            runtime["python"] = f"{runtime['python']}-tampered"

        cases = (
            (
                "overlap arithmetic",
                mutate_overlap_count,
                "top-k overlap count/Jaccard arithmetic differs",
            ),
            (
                "in-range Spearman integrity",
                swap_in_range_spearman,
                "result integrity SHA-256 differs",
            ),
            (
                "nested provenance integrity",
                mutate_nested_provenance,
                "result integrity SHA-256 differs",
            ),
        )
        for label, mutate, expected_error in cases:
            with self.subTest(label=label), tempfile.TemporaryDirectory() as temp_dir:
                paths, _ = write_fixture(Path(temp_dir))
                result = sensitivity.run_sensitivity(paths)
                artifact_hashes_before = output_hashes(paths.output_dir)
                marker_before = paths.metadata_path.read_bytes()

                mutate(result)
                with self.assertRaisesRegex(AssertionError, expected_error):
                    sensitivity.export_sensitivity(result, paths)

                self.assertEqual(
                    artifact_hashes_before,
                    output_hashes(paths.output_dir),
                )
                self.assertEqual(marker_before, paths.metadata_path.read_bytes())
                self.assertEqual(
                    [
                        path.name
                        for path in paths.output_dir.iterdir()
                        if path.suffix == ".tmp"
                    ],
                    [],
                )

    def test_atomic_export_writes_metadata_last_and_cleans_failed_generation(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            paths, _ = write_fixture(Path(temp_dir))
            result = sensitivity.run_sensitivity(paths)
            original_write_json = sensitivity._atomic_write_json

            def assert_artifacts_then_write(
                payload: object, destination: Path
            ) -> None:
                self.assertFalse(paths.metadata_path.exists())
                expected = {
                    *(filename for filename, _ in sensitivity.EXPORT_TABLES),
                    sensitivity.SENSITIVITY_REPORT_NAME,
                }
                self.assertEqual(
                    {path.name for path in paths.output_dir.iterdir()} & expected,
                    expected,
                )
                self.assertEqual(set(payload["artifacts"]), expected)  # type: ignore[index]
                original_write_json(payload, destination)  # type: ignore[arg-type]

            with mock.patch.object(
                sensitivity,
                "_atomic_write_json",
                side_effect=assert_artifacts_then_write,
            ):
                sensitivity.export_sensitivity(result, paths)
            self.assertTrue(paths.metadata_path.is_file())

            original_write_csv = sensitivity._atomic_write_csv
            calls = 0

            def fail_during_second_table(
                frame: pd.DataFrame, destination: Path
            ) -> dict[str, object]:
                nonlocal calls
                calls += 1
                if calls == 1:
                    return original_write_csv(frame, destination)

                def partial_then_fail(
                    temporary: object, *args: object, **kwargs: object
                ) -> None:
                    Path(temporary).write_bytes(b"partial sensitivity table")
                    raise RuntimeError("synthetic sensitivity export failure")

                with mock.patch.object(
                    pd.DataFrame,
                    "to_csv",
                    side_effect=partial_then_fail,
                ):
                    return original_write_csv(frame, destination)

            with mock.patch.object(
                sensitivity,
                "_atomic_write_csv",
                side_effect=fail_during_second_table,
            ):
                with self.assertRaisesRegex(
                    RuntimeError, "synthetic sensitivity export failure"
                ):
                    sensitivity.export_sensitivity(result, paths)

            self.assertGreaterEqual(calls, 2)
            self.assertFalse(paths.metadata_path.exists())
            self.assertEqual(
                [path.name for path in paths.output_dir.iterdir() if path.suffix == ".tmp"],
                [],
            )
            self.assertTrue(
                (paths.output_dir / sensitivity.SENSITIVITY_LOCK_NAME).is_file()
            )

    def test_two_runs_have_identical_csv_and_markdown_hashes(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            paths, _ = write_fixture(Path(temp_dir))
            sensitivity.run_sensitivity(paths)
            first_hashes = output_hashes(paths.output_dir)
            first_metadata = json.loads(paths.metadata_path.read_text(encoding="utf-8"))
            sensitivity.run_sensitivity(paths)
            second_hashes = output_hashes(paths.output_dir)
            second_metadata = json.loads(paths.metadata_path.read_text(encoding="utf-8"))
            self.assertEqual(len(first_hashes), 5)
            self.assertEqual(first_hashes, second_hashes)
            self.assertEqual(
                first_metadata["sensitivity_fingerprint"],
                second_metadata["sensitivity_fingerprint"],
            )

    def test_cli_emits_one_private_json_line_with_api_parity(self) -> None:
        env = os.environ.copy()
        env["PYTHONPATH"] = os.pathsep.join(
            filter(None, (str(PROJECT_ROOT), env.get("PYTHONPATH")))
        )
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            cli_paths, _ = write_fixture(root, output_name="cli_outputs")
            command = [
                sys.executable,
                "-m",
                "rtu_sensitivity",
                "--scored-windows-path",
                str(cli_paths.scored_windows_path),
                "--analysis-metadata-path",
                str(cli_paths.analysis_metadata_path),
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
            stdout_lines = completed.stdout.strip().splitlines()
            self.assertEqual(len(stdout_lines), 1)
            payload = json.loads(stdout_lines[0])
            self.assertEqual(
                payload,
                {
                    "artifacts": 5,
                    "decision_scenarios": 3,
                    "equipment_aliases": 3,
                    "input_rows": 72,
                    "scan_cache_fingerprint": "f" * 64,
                    "sensitivity_code_version": sensitivity.SENSITIVITY_CODE_VERSION,
                    "sensitivity_schema_version": sensitivity.SENSITIVITY_SCHEMA_VERSION,
                    "weight_scenarios": 18,
                },
            )

            api_paths = sensitivity.SensitivityPaths(
                scored_windows_path=cli_paths.scored_windows_path,
                analysis_metadata_path=cli_paths.analysis_metadata_path,
                output_dir=root / "api_outputs",
            )
            api_result = sensitivity.run_sensitivity(api_paths)
            self.assertEqual(payload["input_rows"], api_result.input_rows)
            self.assertEqual(
                payload["equipment_aliases"], api_result.equipment_alias_count
            )
            self.assertEqual(
                payload["weight_scenarios"], len(api_result.weight_scenario_summary)
            )
            self.assertEqual(
                payload["decision_scenarios"],
                len(api_result.decision_threshold_summary),
            )
            self.assertEqual(
                output_hashes(cli_paths.output_dir), output_hashes(api_paths.output_dir)
            )

            public_streams = completed.stdout + completed.stderr
            self.assertNotIn(str(root.resolve()), public_streams)
            for raw_name in RAW_MODULE_NAMES:
                self.assertNotIn(raw_name, public_streams)
            metadata = json.loads(cli_paths.metadata_path.read_text(encoding="utf-8"))
            self.assertEqual(len(metadata["artifacts"]), 5)
            self.assertEqual(
                metadata["privacy"]["alias_scope"],
                "output-local pseudonymization",
            )
            self.assertFalse(metadata["privacy"]["anonymous_or_linkage_safe"])
            self.assertFalse(metadata["privacy"]["exports_raw_equipment_names"])
            self.assertFalse(metadata["privacy"]["exports_window_timestamps"])
            self.assertTrue(metadata["privacy"]["repository_context_linkability"])
            self.assertFalse(metadata["privacy"]["public_release_safe"])


if __name__ == "__main__":
    unittest.main()
