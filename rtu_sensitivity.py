from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import math
import os
import sys
import tempfile
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from pathlib import Path
from types import MappingProxyType
from typing import Any

import numpy as np
import pandas as pd

import rtu_efficiency_analysis
import rtu_efficiency_scan
import rtu_provenance
from rtu_efficiency_analysis import (
    DEFAULT_ANALYSIS_CONFIG,
    DEFAULT_COMPONENT_WEIGHTS,
)
from rtu_efficiency_scan import MODULE_COL
from rtu_provenance import build_provenance, sha256_file


SENSITIVITY_SCHEMA_VERSION = 1
SENSITIVITY_CODE_VERSION = "rtu-sensitivity-v1"
SENSITIVITY_METADATA_NAME = "sensitivity_metadata.json"
SENSITIVITY_LOCK_NAME = ".sensitivity.lock"
SENSITIVITY_REPORT_NAME = "SENSITIVITY_REPORT.md"
SENSITIVITY_CODE_PATHS = (
    Path(__file__),
    Path(rtu_efficiency_analysis.__file__),
    Path(rtu_efficiency_scan.__file__),
    Path(rtu_provenance.__file__),
)

COMPONENT_COLUMNS = tuple(name for name, _ in DEFAULT_COMPONENT_WEIGHTS)
REQUIRED_INPUT_COLUMNS = (
    MODULE_COL,
    "window_start",
    "diagnostic_risk_score",
    *COMPONENT_COLUMNS,
    "watch_flag",
    "high_risk_flag",
)
DEFAULT_DECISION_QUANTILES = (
    (0.900, 0.950),
    (
        DEFAULT_ANALYSIS_CONFIG.risk_watch_quantile,
        DEFAULT_ANALYSIS_CONFIG.risk_high_quantile,
    ),
    (0.990, 0.995),
)
DEFAULT_WEIGHT_MULTIPLIERS = (0.75, 1.25)
MAX_BASELINE_SCORE_ATOL = 1e-10

CAVEAT = (
    "This label-free sensitivity analysis measures ranking stability only; "
    "it does not estimate accuracy, false-positive rate, fault probability, "
    "energy efficiency, or standards compliance. Upstream raw-measurement "
    "PF and voltage thresholds remain fixed; only post-scan component weights "
    "and watch/high decision quantiles are varied. Decision quantiles change "
    "nested selection-set sizes, not rank order. One-at-a-time perturbations "
    "cover only the declared analyst-chosen grid and do not establish joint "
    "robustness, feature independence, or absence of correlated double-counting."
    " Equipment IDs are output-local pseudonyms, not anonymous or linkage-safe; "
    "companion repository summaries that contain raw equipment names can permit "
    "re-linkage, so these artifacts are not approved for public release."
)

WEIGHT_SUMMARY_COLUMNS = (
    "scenario_id",
    "scenario_type",
    "changed_component",
    "weight_multiplier",
    *tuple(f"weight_{name}" for name in COMPONENT_COLUMNS),
    "window_spearman_vs_baseline",
    "median_abs_normalized_rank_shift",
    "p95_abs_normalized_rank_shift",
    "top_k",
    "top_k_overlap_count",
    "top_k_jaccard_vs_baseline",
    "top_1pct_count",
    "top_1pct_overlap_count",
    "top_1pct_jaccard_vs_baseline",
    "risk_mean",
    "risk_std",
    "risk_min",
    "risk_max",
)
DECISION_SUMMARY_COLUMNS = (
    "scenario_id",
    "watch_quantile",
    "high_quantile",
    "watch_threshold",
    "high_threshold",
    "watch_count",
    "high_count",
    "watch_overlap_count",
    "watch_jaccard_vs_baseline",
    "high_overlap_count",
    "high_jaccard_vs_baseline",
)
EQUIPMENT_SCENARIO_COLUMNS = (
    "scenario_id",
    "equipment_alias",
    "tail_quantile",
    "tail_mean_score",
    "rank",
)
EQUIPMENT_STABILITY_COLUMNS = (
    "equipment_alias",
    "scenario_count",
    "baseline_rank",
    "best_rank",
    "worst_rank",
    "rank_range",
    "mean_rank",
    "rank_std",
    "baseline_tail_mean_score",
    "min_tail_mean_score",
    "max_tail_mean_score",
)
EXPORT_TABLES = (
    ("weight_scenario_summary.csv", "weight_scenario_summary"),
    ("decision_threshold_summary.csv", "decision_threshold_summary"),
    ("equipment_scenario_ranks.csv", "equipment_scenario_ranks"),
    ("equipment_rank_stability.csv", "equipment_rank_stability"),
)


@dataclass(frozen=True)
class SensitivityConfig:
    """Parameters for label-free post-scan stability analysis."""

    top_k: int = 50
    equipment_tail_quantile: float = 0.95
    decision_quantiles: tuple[tuple[float, float], ...] = (
        DEFAULT_DECISION_QUANTILES
    )
    weight_multipliers: tuple[float, ...] = DEFAULT_WEIGHT_MULTIPLIERS
    include_equal_weight_stress: bool = True
    component_weights: tuple[tuple[str, float], ...] = DEFAULT_COMPONENT_WEIGHTS
    component_clip_min: float = DEFAULT_ANALYSIS_CONFIG.component_clip_min
    component_clip_max: float = DEFAULT_ANALYSIS_CONFIG.component_clip_max
    baseline_score_atol: float = MAX_BASELINE_SCORE_ATOL

    def __post_init__(self) -> None:
        if isinstance(self.top_k, bool) or not isinstance(self.top_k, int):
            raise ValueError("top_k must be an integer")
        if self.top_k <= 0:
            raise ValueError("top_k must be positive")
        if not 0 < float(self.equipment_tail_quantile) < 1:
            raise ValueError("equipment_tail_quantile must be strictly between zero and one")
        if not self.decision_quantiles:
            raise ValueError("decision_quantiles cannot be empty")
        normalized_pairs: list[tuple[float, float]] = []
        for pair in self.decision_quantiles:
            if len(pair) != 2:
                raise ValueError("each decision quantile entry must contain two values")
            watch, high = (float(pair[0]), float(pair[1]))
            if not (0 < watch < high < 1):
                raise ValueError("decision quantiles must satisfy 0 < watch < high < 1")
            normalized_pairs.append((watch, high))
        if len(set(normalized_pairs)) != len(normalized_pairs):
            raise ValueError("decision quantile pairs must be unique")
        baseline_pair = (
            float(DEFAULT_ANALYSIS_CONFIG.risk_watch_quantile),
            float(DEFAULT_ANALYSIS_CONFIG.risk_high_quantile),
        )
        if baseline_pair not in normalized_pairs:
            raise ValueError("decision_quantiles must include the canonical baseline pair")

        if not self.weight_multipliers:
            raise ValueError("weight_multipliers cannot be empty")
        multipliers = tuple(float(value) for value in self.weight_multipliers)
        if any(not math.isfinite(value) or value <= 0 for value in multipliers):
            raise ValueError("weight multipliers must be finite and positive")
        if any(math.isclose(value, 1.0, rel_tol=0, abs_tol=1e-12) for value in multipliers):
            raise ValueError("weight multipliers must differ from one")
        if len(set(multipliers)) != len(multipliers):
            raise ValueError("weight multipliers must be unique")
        if not isinstance(self.include_equal_weight_stress, bool):
            raise ValueError("include_equal_weight_stress must be boolean")

        names = tuple(name for name, _ in self.component_weights)
        if names != COMPONENT_COLUMNS:
            raise ValueError("component weights must use the canonical ordered components")
        weights = tuple(float(weight) for _, weight in self.component_weights)
        if any(not math.isfinite(weight) or weight < 0 for weight in weights):
            raise ValueError("component weights must be finite and non-negative")
        if not math.isclose(sum(weights), 1.0, rel_tol=0, abs_tol=1e-12):
            raise ValueError("component weights must sum to one")
        canonical_weights = tuple(
            float(weight) for _, weight in DEFAULT_COMPONENT_WEIGHTS
        )
        if weights != canonical_weights:
            raise ValueError("baseline component weights must match the canonical analysis")
        if not math.isfinite(float(self.component_clip_min)) or not math.isfinite(
            float(self.component_clip_max)
        ):
            raise ValueError("component clip bounds must be finite")
        if self.component_clip_min > self.component_clip_max:
            raise ValueError("component clip bounds are reversed")
        if (
            float(self.component_clip_min)
            != float(DEFAULT_ANALYSIS_CONFIG.component_clip_min)
            or float(self.component_clip_max)
            != float(DEFAULT_ANALYSIS_CONFIG.component_clip_max)
        ):
            raise ValueError("component clip bounds must match the canonical analysis")
        if (
            not math.isfinite(float(self.baseline_score_atol))
            or self.baseline_score_atol <= 0
            or self.baseline_score_atol > MAX_BASELINE_SCORE_ATOL
        ):
            raise ValueError(
                "baseline_score_atol must be finite, positive, and at most 1e-10"
            )

    def to_dict(self) -> dict[str, Any]:
        payload = asdict(self)
        payload["decision_quantiles"] = [
            {"watch": float(watch), "high": float(high)}
            for watch, high in self.decision_quantiles
        ]
        payload["weight_multipliers"] = [
            float(value) for value in self.weight_multipliers
        ]
        payload["component_weights"] = {
            name: float(weight) for name, weight in self.component_weights
        }
        return payload


DEFAULT_SENSITIVITY_CONFIG = SensitivityConfig()


@dataclass(frozen=True)
class SensitivityPaths:
    scored_windows_path: Path
    analysis_metadata_path: Path
    output_dir: Path

    def __post_init__(self) -> None:
        object.__setattr__(self, "scored_windows_path", Path(self.scored_windows_path))
        object.__setattr__(
            self, "analysis_metadata_path", Path(self.analysis_metadata_path)
        )
        object.__setattr__(self, "output_dir", Path(self.output_dir))

    @property
    def metadata_path(self) -> Path:
        return self.output_dir / SENSITIVITY_METADATA_NAME


@dataclass(frozen=True)
class SensitivityInput:
    frame: pd.DataFrame
    scored_artifact: Mapping[str, Any]
    analysis_metadata_artifact: Mapping[str, Any]
    scan_cache_fingerprint: str
    analysis_code_version: str
    analysis_config: Mapping[str, Any]
    unit_config: Mapping[str, Any]
    raw_source: Mapping[str, Any]


@dataclass(frozen=True)
class SensitivityResult:
    config: SensitivityConfig
    input_rows: int
    equipment_alias_count: int
    scan_cache_fingerprint: str
    analysis_code_version: str
    analysis_config: Mapping[str, Any]
    unit_config: Mapping[str, Any]
    raw_source: Mapping[str, Any]
    scored_artifact: Mapping[str, Any]
    analysis_metadata_artifact: Mapping[str, Any]
    provenance: Mapping[str, Any]
    weight_scenario_summary: pd.DataFrame
    decision_threshold_summary: pd.DataFrame
    equipment_scenario_ranks: pd.DataFrame
    equipment_rank_stability: pd.DataFrame
    report_markdown: str
    result_integrity_sha256: str

    def export_tables(self) -> dict[str, pd.DataFrame]:
        return {
            filename: getattr(self, field)
            for filename, field in EXPORT_TABLES
        }


def _hash_artifact(path: Path, *, include_rows: bool = False) -> dict[str, Any]:
    digest = hashlib.sha256()
    size_bytes = 0
    line_count = 0
    last_byte = b""
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(8 * 1024 * 1024), b""):
            digest.update(chunk)
            size_bytes += len(chunk)
            if include_rows:
                line_count += chunk.count(b"\n")
                last_byte = chunk[-1:]
    record: dict[str, Any] = {
        "path": path.name,
        "bytes": size_bytes,
        "sha256": digest.hexdigest(),
    }
    if include_rows:
        if size_bytes and last_byte != b"\n":
            line_count += 1
        record["rows"] = max(line_count - 1, 0)
    return record


def _require_sha256(value: Any, label: str) -> str:
    normalized = str(value).lower()
    if len(normalized) != 64 or any(
        character not in "0123456789abcdef" for character in normalized
    ):
        raise ValueError(f"{label} must be a 64-character SHA-256")
    return normalized


def _load_json_object(path: Path, label: str) -> dict[str, Any]:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"cannot read {label}: {path.name}") from exc
    if not isinstance(payload, dict):
        raise ValueError(f"{label} must contain a JSON object")
    return payload


@contextmanager
def _analysis_source_lock(paths: SensitivityPaths) -> Iterator[None]:
    """Hold a shared lock while snapshotting analysis metadata and scored rows."""

    lock_path = paths.analysis_metadata_path.parent / ".analysis.lock"
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with lock_path.open("a+b") as stream:
        fcntl.flock(stream.fileno(), fcntl.LOCK_SH)
        try:
            yield
        finally:
            fcntl.flock(stream.fileno(), fcntl.LOCK_UN)


def _load_sensitivity_input_unlocked(
    paths: SensitivityPaths,
    config: SensitivityConfig = DEFAULT_SENSITIVITY_CONFIG,
) -> SensitivityInput:
    """Load and verify the canonical scored-window artifact without raw telemetry."""

    if not isinstance(paths, SensitivityPaths):
        raise TypeError("paths must be SensitivityPaths")
    if not isinstance(config, SensitivityConfig):
        raise TypeError("config must be SensitivityConfig")
    metadata = _load_json_object(paths.analysis_metadata_path, "analysis metadata")
    if metadata.get("schema_version") != 1:
        raise ValueError("analysis metadata schema must be v1")
    artifacts = metadata.get("artifacts")
    if not isinstance(artifacts, dict):
        raise ValueError("analysis metadata artifacts are missing")
    expected = artifacts.get(paths.scored_windows_path.name)
    if not isinstance(expected, dict):
        raise ValueError("analysis metadata does not bind the scored-window artifact")
    source_stat_before = paths.scored_windows_path.stat()
    actual = _hash_artifact(paths.scored_windows_path, include_rows=True)
    normalized_expected = {
        "path": str(expected.get("path")),
        "bytes": int(expected.get("bytes", -1)),
        "sha256": _require_sha256(expected.get("sha256"), "scored artifact SHA"),
        "rows": int(expected.get("rows", -1)),
    }
    if actual != normalized_expected:
        raise ValueError("scored-window artifact differs from analysis metadata")
    if actual["rows"] <= 0:
        raise ValueError("scored-window artifact must contain data rows")

    try:
        header = pd.read_csv(paths.scored_windows_path, nrows=0).columns.tolist()
    except (OSError, UnicodeError, ValueError, pd.errors.ParserError):
        raise ValueError(
            f"cannot parse scored-window header: {paths.scored_windows_path.name}"
        ) from None
    missing = [column for column in REQUIRED_INPUT_COLUMNS if column not in header]
    if missing:
        raise ValueError(f"scored-window artifact is missing required columns: {missing}")
    flag_columns = ("watch_flag", "high_risk_flag")
    dtype = {MODULE_COL: "string", **{column: "string" for column in flag_columns}}
    dtype.update(
        {
            column: "float64"
            for column in REQUIRED_INPUT_COLUMNS
            if column not in {MODULE_COL, "window_start", *flag_columns}
        }
    )
    try:
        frame = pd.read_csv(
            paths.scored_windows_path,
            usecols=list(REQUIRED_INPUT_COLUMNS),
            dtype=dtype,
            keep_default_na=False,
        )
    except (OSError, UnicodeError, ValueError, pd.errors.ParserError):
        raise ValueError(
            f"cannot parse scored-window columns: {paths.scored_windows_path.name}"
        ) from None
    if len(frame) != actual["rows"]:
        raise ValueError("loaded scored-window row count differs from metadata")
    if frame[MODULE_COL].isna().any() or frame[MODULE_COL].str.strip().eq("").any():
        raise ValueError("scored-window equipment key must be non-empty")
    try:
        frame["window_start"] = pd.to_datetime(
            frame["window_start"], errors="raise"
        )
    except (TypeError, ValueError) as exc:
        raise ValueError("scored-window local time is invalid") from exc
    if frame["window_start"].isna().any():
        raise ValueError("scored-window local time must be non-null")
    if frame.duplicated([MODULE_COL, "window_start"]).any():
        raise ValueError("scored-window equipment/time keys must be unique")
    for column in flag_columns:
        normalized = frame[column].str.strip().str.lower()
        if not normalized.isin(("true", "false")).all():
            raise ValueError(f"scored-window {column} must contain only booleans")
        frame[column] = normalized.eq("true")
    numeric = frame.loc[:, ["diagnostic_risk_score", *COMPONENT_COLUMNS]]
    if not np.isfinite(numeric.to_numpy(dtype="float64", copy=False)).all():
        raise ValueError("scored-window components must be finite")

    component_matrix = np.clip(
        frame.loc[:, list(COMPONENT_COLUMNS)].to_numpy(dtype="float64"),
        config.component_clip_min,
        config.component_clip_max,
    )
    baseline_weights = np.array(
        [weight for _, weight in config.component_weights], dtype="float64"
    )
    recomputed = component_matrix @ baseline_weights
    stored = frame["diagnostic_risk_score"].to_numpy(dtype="float64")
    if not np.allclose(
        recomputed,
        stored,
        rtol=0,
        atol=config.baseline_score_atol,
        equal_nan=False,
    ):
        max_difference = float(np.max(np.abs(recomputed - stored)))
        raise ValueError(
            "canonical baseline risk score differs from component weights "
            f"(max_abs_difference={max_difference:.3g})"
        )
    watch_threshold = float(
        np.quantile(stored, DEFAULT_ANALYSIS_CONFIG.risk_watch_quantile)
    )
    high_threshold = float(
        np.quantile(stored, DEFAULT_ANALYSIS_CONFIG.risk_high_quantile)
    )
    if not np.array_equal(
        stored >= watch_threshold,
        frame["watch_flag"].to_numpy(dtype="bool"),
    ):
        raise ValueError("canonical watch flags differ from the baseline quantile")
    if not np.array_equal(
        stored >= high_threshold,
        frame["high_risk_flag"].to_numpy(dtype="bool"),
    ):
        raise ValueError("canonical high-risk flags differ from the baseline quantile")

    fingerprint = _require_sha256(
        metadata.get("scan_cache_fingerprint"), "scan cache fingerprint"
    )
    analysis_code_version = metadata.get("analysis_code_version")
    if analysis_code_version != rtu_efficiency_analysis.ANALYSIS_CODE_VERSION:
        raise ValueError("analysis code version differs from the current implementation")
    generator = metadata.get("generator")
    if not isinstance(generator, dict):
        raise ValueError("analysis generator identity is missing")
    expected_analysis_generator = {
        "path": Path(rtu_efficiency_analysis.__file__).name,
        "sha256": sha256_file(rtu_efficiency_analysis.__file__),
    }
    if generator != expected_analysis_generator:
        raise ValueError("analysis generator identity differs from the current implementation")
    analysis_config = metadata.get("analysis_config")
    if not isinstance(analysis_config, dict) or not isinstance(
        analysis_config.get("scan_contract"), dict
    ):
        raise ValueError("analysis config or frozen scan contract is missing")
    expected_component_weights = {
        name: float(weight) for name, weight in config.component_weights
    }
    if analysis_config.get("component_weights") != expected_component_weights:
        raise ValueError("analysis component weights differ from the sensitivity baseline")
    try:
        upstream_clip_min = float(analysis_config["component_clip_min"])
        upstream_clip_max = float(analysis_config["component_clip_max"])
        upstream_watch = float(analysis_config["risk_watch_quantile"])
        upstream_high = float(analysis_config["risk_high_quantile"])
    except (KeyError, TypeError, ValueError):
        raise ValueError("analysis score or decision contract is incomplete") from None
    if (
        upstream_clip_min != float(config.component_clip_min)
        or upstream_clip_max != float(config.component_clip_max)
    ):
        raise ValueError("analysis component clip bounds differ from sensitivity")
    if (
        upstream_watch != float(DEFAULT_ANALYSIS_CONFIG.risk_watch_quantile)
        or upstream_high != float(DEFAULT_ANALYSIS_CONFIG.risk_high_quantile)
    ):
        raise ValueError("analysis decision quantiles differ from the canonical baseline")
    unit_config = metadata.get("unit_config")
    if not isinstance(unit_config, dict):
        raise ValueError("analysis unit config is missing")
    raw_source = metadata.get("source")
    if not isinstance(raw_source, dict):
        raise ValueError("analysis raw-source provenance is missing")
    raw_file_name = raw_source.get("file_name")
    if (
        not isinstance(raw_file_name, str)
        or not raw_file_name
        or Path(raw_file_name).name != raw_file_name
    ):
        raise ValueError("analysis raw-source file name must be a basename")
    try:
        raw_size_bytes = int(raw_source.get("size_bytes", -1))
    except (TypeError, ValueError):
        raise ValueError("analysis raw-source size must be an integer") from None
    if raw_size_bytes < 0:
        raise ValueError("analysis raw-source size must be non-negative")
    normalized_raw_source = {
        "file_name": raw_file_name,
        "size_bytes": raw_size_bytes,
        "sha256": _require_sha256(raw_source.get("sha256"), "raw source SHA"),
    }
    analysis_metadata_artifact = _hash_artifact(
        paths.analysis_metadata_path, include_rows=False
    )
    source_stat_after = paths.scored_windows_path.stat()
    if (
        source_stat_before.st_size,
        source_stat_before.st_mtime_ns,
    ) != (
        source_stat_after.st_size,
        source_stat_after.st_mtime_ns,
    ):
        raise RuntimeError(
            f"scored-window source changed while loading: {paths.scored_windows_path.name}"
        )
    return SensitivityInput(
        frame=frame,
        scored_artifact=MappingProxyType(actual),
        analysis_metadata_artifact=MappingProxyType(analysis_metadata_artifact),
        scan_cache_fingerprint=fingerprint,
        analysis_code_version=analysis_code_version,
        analysis_config=MappingProxyType(dict(analysis_config)),
        unit_config=MappingProxyType(dict(unit_config)),
        raw_source=MappingProxyType(normalized_raw_source),
    )


def load_sensitivity_input(
    paths: SensitivityPaths,
    config: SensitivityConfig = DEFAULT_SENSITIVITY_CONFIG,
) -> SensitivityInput:
    """Load one generation of canonical scored windows under a shared lock."""

    if not isinstance(paths, SensitivityPaths):
        raise TypeError("paths must be SensitivityPaths")
    with _analysis_source_lock(paths):
        return _load_sensitivity_input_unlocked(paths, config)


def _factor_token(value: float) -> str:
    return format(value, ".12g").replace("-", "m").replace(".", "p")


def build_weight_scenarios(
    config: SensitivityConfig = DEFAULT_SENSITIVITY_CONFIG,
) -> tuple[tuple[str, str, float, np.ndarray], ...]:
    """Return the canonical baseline plus one-at-a-time normalized perturbations."""

    if not isinstance(config, SensitivityConfig):
        raise TypeError("config must be SensitivityConfig")
    base = np.array([weight for _, weight in config.component_weights], dtype="float64")
    scenarios: list[tuple[str, str, float, np.ndarray]] = [
        ("baseline", "baseline", 1.0, base.copy())
    ]
    for index, component in enumerate(COMPONENT_COLUMNS):
        for multiplier in config.weight_multipliers:
            weights = base.copy()
            weights[index] *= float(multiplier)
            total = float(weights.sum())
            if not math.isfinite(total) or total <= 0:
                raise ValueError("perturbed component weights cannot be normalized")
            weights /= total
            scenarios.append(
                (
                    f"{component}_x{_factor_token(float(multiplier))}",
                    component,
                    float(multiplier),
                    weights,
                )
            )
    if config.include_equal_weight_stress:
        equal_weights = np.full(
            len(COMPONENT_COLUMNS), 1.0 / len(COMPONENT_COLUMNS), dtype="float64"
        )
        scenarios.append(
            ("equal_weight_stress", "all_components", 1.0, equal_weights)
        )
    return tuple(scenarios)


def _spearman(values: np.ndarray, baseline_ranks: np.ndarray) -> float:
    ranks = pd.Series(values).rank(method="average").to_numpy(dtype="float64")
    if np.array_equal(ranks, baseline_ranks):
        return 1.0
    left = ranks - ranks.mean()
    right = baseline_ranks - baseline_ranks.mean()
    denominator = float(np.sqrt(np.dot(left, left) * np.dot(right, right)))
    if denominator == 0:
        return 0.0
    return float(np.dot(left, right) / denominator)


def _jaccard(left: set[int], right: set[int]) -> tuple[int, float]:
    overlap = len(left & right)
    union = len(left | right)
    return overlap, 1.0 if union == 0 else overlap / union


def _top_indices(
    scores: np.ndarray,
    module_codes: np.ndarray,
    window_codes: np.ndarray,
    top_k: int,
) -> set[int]:
    order = np.lexsort((window_codes, module_codes, -scores))
    return set(int(index) for index in order[:top_k])


def _decision_id(watch: float, high: float) -> str:
    return f"watch_{_factor_token(watch)}_high_{_factor_token(high)}"


def _canonical_fingerprint(payload: Mapping[str, Any]) -> str:
    encoded = json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _canonical_result_integrity_sha256(
    context: Mapping[str, Any],
    tables: Sequence[tuple[str, pd.DataFrame]],
    report_markdown: str,
) -> str:
    """Hash all export inputs without relying on mutable object identity."""

    digest = hashlib.sha256()
    digest.update(b"rtu-sensitivity-result-integrity-v1\0")
    context_payload = json.dumps(
        context,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")
    context_name = b"result_context.json"
    digest.update(len(context_name).to_bytes(8, "big"))
    digest.update(context_name)
    digest.update(len(context_payload).to_bytes(8, "big"))
    digest.update(context_payload)
    for filename, frame in tables:
        encoded_name = filename.encode("utf-8")
        csv_text = frame.to_csv(
            index=False,
            float_format="%.12g",
            lineterminator="\n",
        )
        if not isinstance(csv_text, str):
            raise AssertionError("canonical sensitivity table serialization failed")
        payload = csv_text.encode("utf-8")
        digest.update(len(encoded_name).to_bytes(8, "big"))
        digest.update(encoded_name)
        digest.update(len(payload).to_bytes(8, "big"))
        digest.update(payload)
    normalized_report = (
        report_markdown
        if report_markdown.endswith("\n")
        else f"{report_markdown}\n"
    ).encode("utf-8")
    report_name = SENSITIVITY_REPORT_NAME.encode("utf-8")
    digest.update(len(report_name).to_bytes(8, "big"))
    digest.update(report_name)
    digest.update(len(normalized_report).to_bytes(8, "big"))
    digest.update(normalized_report)
    return digest.hexdigest()


def _result_integrity_context(
    *,
    config: SensitivityConfig,
    input_rows: int,
    equipment_alias_count: int,
    scan_cache_fingerprint: str,
    analysis_code_version: str,
    analysis_config: Mapping[str, Any],
    unit_config: Mapping[str, Any],
    raw_source: Mapping[str, Any],
    scored_artifact: Mapping[str, Any],
    analysis_metadata_artifact: Mapping[str, Any],
    provenance: Mapping[str, Any],
) -> dict[str, Any]:
    return {
        "config": config.to_dict(),
        "input_rows": input_rows,
        "equipment_alias_count": equipment_alias_count,
        "scan_cache_fingerprint": scan_cache_fingerprint,
        "analysis_code_version": analysis_code_version,
        "analysis_config": dict(analysis_config),
        "unit_config": dict(unit_config),
        "raw_source": dict(raw_source),
        "scored_artifact": dict(scored_artifact),
        "analysis_metadata_artifact": dict(analysis_metadata_artifact),
        "provenance": dict(provenance),
    }


def _build_report(
    *,
    input_rows: int,
    equipment_alias_count: int,
    weights: pd.DataFrame,
    decisions: pd.DataFrame,
    stability: pd.DataFrame,
    config: SensitivityConfig,
) -> str:
    local = weights.loc[weights["scenario_type"] == "local_weight"]
    stress = weights.loc[weights["scenario_type"] == "structural_stress"]
    local_min_spearman = float(local["window_spearman_vs_baseline"].min())
    local_min_top_k = float(local["top_k_jaccard_vs_baseline"].min())
    local_min_top_1pct = float(local["top_1pct_jaccard_vs_baseline"].min())
    local_max_p95_shift = float(local["p95_abs_normalized_rank_shift"].max())
    max_rank_range = int(stability["rank_range"].max())
    most_sensitive = stability.sort_values(
        ["rank_range", "equipment_alias"], ascending=[False, True]
    ).iloc[0]
    watch_min = int(decisions["watch_count"].min())
    watch_max = int(decisions["watch_count"].max())
    high_min = int(decisions["high_count"].min())
    high_max = int(decisions["high_count"].max())
    local_scenarios = 1 + len(COMPONENT_COLUMNS) * len(
        config.weight_multipliers
    )
    stress_scenarios = len(weights) - local_scenarios
    multiplier_text = "/".join(
        f"{float(value):g}×" for value in config.weight_multipliers
    )
    effective_top_k = min(config.top_k, input_rows)
    rank_scope = (
        "equal-weight 구조 stress를 포함한 전체"
        if config.include_equal_weight_stress
        else "baseline과 국소 가중치"
    )
    return f"""# RTU 진단 점수 민감도·순위 안정성 보고서

## 범위

- 입력: canonical scored 15분 window **{input_rows:,}개**, 출력 내부 가명 설비 ID **{equipment_alias_count}개**
- 가중치 시나리오: baseline + 8개 성분별 {multiplier_text} 국소 배수 + equal-weight stress {stress_scenarios}개 = **{len(weights)}개**
- 의사결정 시나리오: watch/high quantile **{len(decisions)}쌍**
- top-k: **{effective_top_k}개**, 설비 대표 점수: 각 설비 window 점수 상위 {(1 - config.equipment_tail_quantile) * 100:.1f}% 평균

## 재현 가능한 안정성 결과

- 국소 {multiplier_text} 가중치 시나리오의 최소 window Spearman 순위상관: **{local_min_spearman:.6f}**
- 국소 가중치 시나리오의 최소 top-{effective_top_k} Jaccard: **{local_min_top_k:.6f}**, 최소 top-1% Jaccard: **{local_min_top_1pct:.6f}**
- 국소 가중치 시나리오의 최대 p95 정규화 절대 순위 이동: **{local_max_p95_shift:.6f}**
{f"- equal-weight 구조 stress의 Spearman: **{float(stress.iloc[0]['window_spearman_vs_baseline']):.6f}**, top-{effective_top_k} Jaccard: **{float(stress.iloc[0]['top_k_jaccard_vs_baseline']):.6f}**, top-1% Jaccard: **{float(stress.iloc[0]['top_1pct_jaccard_vs_baseline']):.6f}**" if not stress.empty else ""}
- {rank_scope} 시나리오의 설비별 최대 순위 범위: **{max_rank_range}위** ({most_sensitive['equipment_alias']})
- decision quantile 변화 시 watch 선택 수: **{watch_min:,}~{watch_max:,}개**, high 선택 수: **{high_min:,}~{high_max:,}개**

세부 수치는 `weight_scenario_summary.csv`, `decision_threshold_summary.csv`,
`equipment_scenario_ranks.csv`, `equipment_rank_stability.csv`에 기록한다.

## 해석 제한

- 이 분석은 정답 라벨이 없는 **순위 안정성 평가**다. accuracy, precision/recall, false-positive rate, 고장 확률 또는 실제 에너지 효율을 추정하지 않는다.
- 원시 5초 계측값의 PF·전압 임계값은 고정했다. 바꾼 것은 post-scan 점수 성분 가중치와 watch/high 의사결정 quantile뿐이다.
- watch/high quantile 변경은 동일한 baseline 점수의 순위를 바꾸지 않고 중첩 선택 집합의 크기만 바꾼다. 따라서 그 Jaccard는 분류 성능이 아니라 선택 범위 변화다.
- {multiplier_text} one-at-a-time 결과는 분석자가 정한 이 grid 안의 국소 민감도다. 여러 가중치의 동시 변화에 대한 일반 강건성, 성분 독립성 또는 상관 성분의 중복 계상 부재를 증명하지 않는다.
- 설비명과 개별 window 시각은 출력하지 않고 결정적 `EQ-01` 형식 별칭과 집계값만 사용한다.
- `EQ-##`는 익명화가 아니라 출력 내부 가명화다. 저장소의 companion 요약에 원 설비명 목록이 있어 저장소 문맥에서는 역연결 가능하므로 linkage-safe하지 않으며 공개 배포용으로 승인되지 않았다.
- 현장 단위·계측기 사양·정비 라벨을 확보하기 전에는 점수 차이를 고장 또는 규격 위반으로 단정할 수 없다.
"""


def analyze_sensitivity(
    sensitivity_input: SensitivityInput,
    config: SensitivityConfig = DEFAULT_SENSITIVITY_CONFIG,
    *,
    provenance: Mapping[str, Any],
) -> SensitivityResult:
    """Compute deterministic tables that omit direct equipment names and times."""

    if not isinstance(sensitivity_input, SensitivityInput):
        raise TypeError("sensitivity_input must be SensitivityInput")
    if not isinstance(config, SensitivityConfig):
        raise TypeError("config must be SensitivityConfig")
    if not isinstance(provenance, Mapping):
        raise TypeError("provenance must be a mapping")
    frame = sensitivity_input.frame
    if frame.empty:
        raise ValueError("sensitivity input cannot be empty")

    modules = sorted(str(value) for value in frame[MODULE_COL].unique())
    alias_by_module = {
        module: f"EQ-{index:02d}" for index, module in enumerate(modules, start=1)
    }
    module_aliases = frame[MODULE_COL].astype(str).map(alias_by_module)
    if module_aliases.isna().any():
        raise AssertionError("equipment alias mapping is incomplete")
    alias_values = module_aliases.to_numpy(dtype="str")
    alias_order = {alias: index for index, alias in enumerate(sorted(alias_by_module.values()))}
    module_codes = np.array([alias_order[value] for value in alias_values], dtype="int32")
    window_codes = frame["window_start"].astype("int64").to_numpy(dtype="int64")

    component_matrix = np.clip(
        frame.loc[:, list(COMPONENT_COLUMNS)].to_numpy(dtype="float64"),
        config.component_clip_min,
        config.component_clip_max,
    )
    baseline_scores = frame["diagnostic_risk_score"].to_numpy(dtype="float64")
    baseline_ranks = pd.Series(baseline_scores).rank(method="average").to_numpy(
        dtype="float64"
    )
    effective_top_k = min(config.top_k, len(frame))
    baseline_top = _top_indices(
        baseline_scores, module_codes, window_codes, effective_top_k
    )
    top_1pct_count = max(1, int(math.ceil(len(frame) * 0.01)))
    baseline_top_1pct = _top_indices(
        baseline_scores, module_codes, window_codes, top_1pct_count
    )

    weight_rows: list[dict[str, Any]] = []
    equipment_rows: list[dict[str, Any]] = []
    for scenario_id, changed_component, multiplier, scenario_weights in (
        build_weight_scenarios(config)
    ):
        scores = (
            baseline_scores.copy()
            if scenario_id == "baseline"
            else component_matrix @ scenario_weights
        )
        top = _top_indices(scores, module_codes, window_codes, effective_top_k)
        overlap, jaccard = _jaccard(top, baseline_top)
        top_1pct = _top_indices(
            scores, module_codes, window_codes, top_1pct_count
        )
        top_1pct_overlap, top_1pct_jaccard = _jaccard(
            top_1pct, baseline_top_1pct
        )
        scenario_ranks = pd.Series(scores).rank(method="average").to_numpy(
            dtype="float64"
        )
        normalized_rank_shift = np.abs(scenario_ranks - baseline_ranks) / max(
            len(frame) - 1, 1
        )
        row: dict[str, Any] = {
            "scenario_id": scenario_id,
            "scenario_type": (
                "baseline"
                if scenario_id == "baseline"
                else (
                    "structural_stress"
                    if scenario_id == "equal_weight_stress"
                    else "local_weight"
                )
            ),
            "changed_component": changed_component,
            "weight_multiplier": multiplier,
            "window_spearman_vs_baseline": _spearman(scores, baseline_ranks),
            "median_abs_normalized_rank_shift": float(
                np.quantile(normalized_rank_shift, 0.50)
            ),
            "p95_abs_normalized_rank_shift": float(
                np.quantile(normalized_rank_shift, 0.95)
            ),
            "top_k": effective_top_k,
            "top_k_overlap_count": overlap,
            "top_k_jaccard_vs_baseline": jaccard,
            "top_1pct_count": top_1pct_count,
            "top_1pct_overlap_count": top_1pct_overlap,
            "top_1pct_jaccard_vs_baseline": top_1pct_jaccard,
            "risk_mean": float(scores.mean()),
            "risk_std": float(scores.std(ddof=0)),
            "risk_min": float(scores.min()),
            "risk_max": float(scores.max()),
        }
        row.update(
            {
                f"weight_{component}": float(weight)
                for component, weight in zip(
                    COMPONENT_COLUMNS, scenario_weights, strict=True
                )
            }
        )
        weight_rows.append(row)

        scenario_equipment: list[tuple[str, float]] = []
        for module_code, alias in enumerate(sorted(alias_by_module.values())):
            equipment_scores = scores[module_codes == module_code]
            threshold = float(
                np.quantile(equipment_scores, config.equipment_tail_quantile)
            )
            tail = equipment_scores[equipment_scores >= threshold]
            tail_mean = float(tail.mean())
            scenario_equipment.append((alias, tail_mean))
        ranked_equipment = sorted(
            scenario_equipment, key=lambda item: (-item[1], item[0])
        )
        for rank, (alias, tail_mean) in enumerate(ranked_equipment, start=1):
            equipment_rows.append(
                {
                    "scenario_id": scenario_id,
                    "equipment_alias": alias,
                    "tail_quantile": float(config.equipment_tail_quantile),
                    "tail_mean_score": tail_mean,
                    "rank": rank,
                }
            )

    weight_summary = pd.DataFrame(weight_rows).loc[:, list(WEIGHT_SUMMARY_COLUMNS)]
    equipment_scenarios = pd.DataFrame(equipment_rows).loc[
        :, list(EQUIPMENT_SCENARIO_COLUMNS)
    ]

    baseline_pair = (
        float(DEFAULT_ANALYSIS_CONFIG.risk_watch_quantile),
        float(DEFAULT_ANALYSIS_CONFIG.risk_high_quantile),
    )
    baseline_watch_threshold = float(np.quantile(baseline_scores, baseline_pair[0]))
    baseline_high_threshold = float(np.quantile(baseline_scores, baseline_pair[1]))
    baseline_watch = set(
        int(index)
        for index in np.flatnonzero(baseline_scores >= baseline_watch_threshold)
    )
    baseline_high = set(
        int(index)
        for index in np.flatnonzero(baseline_scores >= baseline_high_threshold)
    )
    decision_rows: list[dict[str, Any]] = []
    for watch_quantile, high_quantile in config.decision_quantiles:
        watch_threshold = float(np.quantile(baseline_scores, watch_quantile))
        high_threshold = float(np.quantile(baseline_scores, high_quantile))
        watch_set = set(
            int(index)
            for index in np.flatnonzero(baseline_scores >= watch_threshold)
        )
        high_set = set(
            int(index)
            for index in np.flatnonzero(baseline_scores >= high_threshold)
        )
        watch_overlap, watch_jaccard = _jaccard(watch_set, baseline_watch)
        high_overlap, high_jaccard = _jaccard(high_set, baseline_high)
        decision_rows.append(
            {
                "scenario_id": _decision_id(watch_quantile, high_quantile),
                "watch_quantile": float(watch_quantile),
                "high_quantile": float(high_quantile),
                "watch_threshold": watch_threshold,
                "high_threshold": high_threshold,
                "watch_count": len(watch_set),
                "high_count": len(high_set),
                "watch_overlap_count": watch_overlap,
                "watch_jaccard_vs_baseline": watch_jaccard,
                "high_overlap_count": high_overlap,
                "high_jaccard_vs_baseline": high_jaccard,
            }
        )
    decision_summary = pd.DataFrame(decision_rows).loc[
        :, list(DECISION_SUMMARY_COLUMNS)
    ]

    baseline_equipment = equipment_scenarios.loc[
        equipment_scenarios["scenario_id"] == "baseline"
    ].set_index("equipment_alias")
    stability_rows: list[dict[str, Any]] = []
    for alias, group in equipment_scenarios.groupby(
        "equipment_alias", observed=True, sort=True
    ):
        ranks = group["rank"].to_numpy(dtype="int64")
        tail_scores = group["tail_mean_score"].to_numpy(dtype="float64")
        stability_rows.append(
            {
                "equipment_alias": str(alias),
                "scenario_count": len(group),
                "baseline_rank": int(baseline_equipment.loc[alias, "rank"]),
                "best_rank": int(ranks.min()),
                "worst_rank": int(ranks.max()),
                "rank_range": int(ranks.max() - ranks.min()),
                "mean_rank": float(ranks.mean()),
                "rank_std": float(ranks.std(ddof=0)),
                "baseline_tail_mean_score": float(
                    baseline_equipment.loc[alias, "tail_mean_score"]
                ),
                "min_tail_mean_score": float(tail_scores.min()),
                "max_tail_mean_score": float(tail_scores.max()),
            }
        )
    stability = pd.DataFrame(stability_rows).loc[
        :, list(EQUIPMENT_STABILITY_COLUMNS)
    ]
    report = _build_report(
        input_rows=len(frame),
        equipment_alias_count=len(alias_by_module),
        weights=weight_summary,
        decisions=decision_summary,
        stability=stability,
        config=config,
    )
    result_integrity_sha256 = _canonical_result_integrity_sha256(
        _result_integrity_context(
            config=config,
            input_rows=len(frame),
            equipment_alias_count=len(alias_by_module),
            scan_cache_fingerprint=sensitivity_input.scan_cache_fingerprint,
            analysis_code_version=sensitivity_input.analysis_code_version,
            analysis_config=sensitivity_input.analysis_config,
            unit_config=sensitivity_input.unit_config,
            raw_source=sensitivity_input.raw_source,
            scored_artifact=sensitivity_input.scored_artifact,
            analysis_metadata_artifact=sensitivity_input.analysis_metadata_artifact,
            provenance=provenance,
        ),
        (
            ("weight_scenario_summary.csv", weight_summary),
            ("decision_threshold_summary.csv", decision_summary),
            ("equipment_scenario_ranks.csv", equipment_scenarios),
            ("equipment_rank_stability.csv", stability),
        ),
        report,
    )
    result = SensitivityResult(
        config=config,
        input_rows=len(frame),
        equipment_alias_count=len(alias_by_module),
        scan_cache_fingerprint=sensitivity_input.scan_cache_fingerprint,
        analysis_code_version=sensitivity_input.analysis_code_version,
        analysis_config=MappingProxyType(dict(sensitivity_input.analysis_config)),
        unit_config=MappingProxyType(dict(sensitivity_input.unit_config)),
        raw_source=MappingProxyType(dict(sensitivity_input.raw_source)),
        scored_artifact=MappingProxyType(dict(sensitivity_input.scored_artifact)),
        analysis_metadata_artifact=MappingProxyType(
            dict(sensitivity_input.analysis_metadata_artifact)
        ),
        provenance=MappingProxyType(dict(provenance)),
        weight_scenario_summary=weight_summary,
        decision_threshold_summary=decision_summary,
        equipment_scenario_ranks=equipment_scenarios,
        equipment_rank_stability=stability,
        report_markdown=report,
        result_integrity_sha256=result_integrity_sha256,
    )
    validate_sensitivity(result)
    return result


def _expected_provenance_generator() -> dict[str, Any]:
    repository = Path(__file__).resolve().parent
    records: list[dict[str, str]] = []
    for path in SENSITIVITY_CODE_PATHS:
        resolved = path.resolve()
        try:
            display = resolved.relative_to(repository).as_posix()
        except ValueError:
            display = resolved.name
        records.append({"path": display, "sha256": sha256_file(resolved)})
    records.sort(key=lambda item: item["path"])
    canonical = json.dumps(
        records,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )
    return {
        "version": SENSITIVITY_CODE_VERSION,
        "code_sha256": hashlib.sha256(canonical.encode("utf-8")).hexdigest(),
        "files": records,
    }


def _require_integral_values(series: pd.Series, label: str) -> np.ndarray:
    if not pd.api.types.is_numeric_dtype(series.dtype) or pd.api.types.is_bool_dtype(
        series.dtype
    ):
        raise AssertionError(f"{label} must be numeric integers")
    values = series.to_numpy(dtype="float64")
    if (
        not np.isfinite(values).all()
        or not np.equal(values, np.rint(values)).all()
        or np.any(np.abs(values) > np.iinfo(np.int64).max)
    ):
        raise AssertionError(f"{label} must contain finite integers")
    return np.rint(values).astype("int64")


def _assert_close(actual: float, expected: float, label: str) -> None:
    if not math.isclose(actual, expected, rel_tol=1e-12, abs_tol=1e-12):
        raise AssertionError(f"{label} differs")


def _jaccard_from_counts(left: int, right: int, overlap: int) -> float:
    union = left + right - overlap
    return 1.0 if union == 0 else overlap / union


def _validate_weight_summary(
    result: SensitivityResult,
    expected_scenarios: Sequence[tuple[str, str, float, np.ndarray]],
) -> list[str]:
    weights = result.weight_scenario_summary
    expected_ids = [scenario_id for scenario_id, _, _, _ in expected_scenarios]
    if len(set(expected_ids)) != len(expected_ids):
        raise AssertionError("configured weight scenario identifiers collide")
    if weights["scenario_id"].tolist() != expected_ids:
        raise AssertionError("weight scenario identity or order differs")

    expected_types = [
        (
            "baseline"
            if scenario_id == "baseline"
            else (
                "structural_stress"
                if scenario_id == "equal_weight_stress"
                else "local_weight"
            )
        )
        for scenario_id in expected_ids
    ]
    expected_components = [component for _, component, _, _ in expected_scenarios]
    expected_multipliers = np.array(
        [multiplier for _, _, multiplier, _ in expected_scenarios], dtype="float64"
    )
    expected_weight_matrix = np.stack(
        [scenario_weights for _, _, _, scenario_weights in expected_scenarios]
    )
    if weights["scenario_type"].tolist() != expected_types:
        raise AssertionError("weight scenario types differ from configuration")
    if weights["changed_component"].tolist() != expected_components:
        raise AssertionError("weight scenario components differ from configuration")
    if not np.allclose(
        weights["weight_multiplier"].to_numpy(dtype="float64"),
        expected_multipliers,
        rtol=0,
        atol=1e-12,
    ):
        raise AssertionError("weight scenario multipliers differ from configuration")
    weight_columns = [f"weight_{component}" for component in COMPONENT_COLUMNS]
    if not np.allclose(
        weights.loc[:, weight_columns].to_numpy(dtype="float64"),
        expected_weight_matrix,
        rtol=0,
        atol=1e-12,
    ):
        raise AssertionError("effective scenario weights differ from configuration")

    expected_top_k = min(result.config.top_k, result.input_rows)
    expected_top_1pct = max(1, int(math.ceil(result.input_rows * 0.01)))
    top_k = _require_integral_values(weights["top_k"], "top-k counts")
    top_k_overlap = _require_integral_values(
        weights["top_k_overlap_count"], "top-k overlap counts"
    )
    top_1pct = _require_integral_values(
        weights["top_1pct_count"], "top-1% counts"
    )
    top_1pct_overlap = _require_integral_values(
        weights["top_1pct_overlap_count"], "top-1% overlap counts"
    )
    if not np.equal(top_k, expected_top_k).all():
        raise AssertionError("effective top-k counts differ from configuration")
    if not np.equal(top_1pct, expected_top_1pct).all():
        raise AssertionError("effective top-1% counts differ from input size")
    if np.any(top_k_overlap < 0) or np.any(top_k_overlap > top_k):
        raise AssertionError("top-k overlap counts are outside set bounds")
    if np.any(top_1pct_overlap < 0) or np.any(top_1pct_overlap > top_1pct):
        raise AssertionError("top-1% overlap counts are outside set bounds")

    for position, (_, row) in enumerate(weights.iterrows()):
        expected_top_k_jaccard = _jaccard_from_counts(
            int(top_k[position]),
            int(top_k[position]),
            int(top_k_overlap[position]),
        )
        _assert_close(
            float(row["top_k_jaccard_vs_baseline"]),
            expected_top_k_jaccard,
            "top-k overlap count/Jaccard arithmetic",
        )
        expected_top_1pct_jaccard = _jaccard_from_counts(
            int(top_1pct[position]),
            int(top_1pct[position]),
            int(top_1pct_overlap[position]),
        )
        _assert_close(
            float(row["top_1pct_jaccard_vs_baseline"]),
            expected_top_1pct_jaccard,
            "top-1% overlap count/Jaccard arithmetic",
        )
        if float(row["risk_std"]) < 0:
            raise AssertionError("scenario risk standard deviation is negative")
        if not (
            float(row["risk_min"]) - 1e-12
            <= float(row["risk_mean"])
            <= float(row["risk_max"]) + 1e-12
        ):
            raise AssertionError("scenario risk summary order differs")
        if float(row["median_abs_normalized_rank_shift"]) > float(
            row["p95_abs_normalized_rank_shift"]
        ) + 1e-12:
            raise AssertionError("scenario rank-shift quantiles are reversed")

    baseline_row = weights.iloc[0]
    if expected_ids[0] != "baseline":
        raise AssertionError("baseline weight scenario must be first")
    for column in (
        "window_spearman_vs_baseline",
        "top_k_jaccard_vs_baseline",
        "top_1pct_jaccard_vs_baseline",
    ):
        _assert_close(float(baseline_row[column]), 1.0, f"baseline {column}")
    for column in (
        "median_abs_normalized_rank_shift",
        "p95_abs_normalized_rank_shift",
    ):
        _assert_close(float(baseline_row[column]), 0.0, f"baseline {column}")
    if int(top_k_overlap[0]) != expected_top_k:
        raise AssertionError("baseline top-k overlap must be exact")
    if int(top_1pct_overlap[0]) != expected_top_1pct:
        raise AssertionError("baseline top-1% overlap must be exact")
    return expected_ids


def _validate_decision_summary(result: SensitivityResult) -> None:
    decisions = result.decision_threshold_summary
    expected_pairs = [
        (float(watch), float(high))
        for watch, high in result.config.decision_quantiles
    ]
    expected_ids = [_decision_id(watch, high) for watch, high in expected_pairs]
    if len(set(expected_ids)) != len(expected_ids):
        raise AssertionError("configured decision scenario identifiers collide")
    if decisions["scenario_id"].tolist() != expected_ids:
        raise AssertionError("decision scenario identity or order differs")
    actual_pairs = decisions.loc[:, ["watch_quantile", "high_quantile"]].to_numpy(
        dtype="float64"
    )
    if not np.allclose(
        actual_pairs,
        np.asarray(expected_pairs, dtype="float64"),
        rtol=0,
        atol=1e-15,
    ):
        raise AssertionError("decision quantiles differ from configuration")

    watch_counts = _require_integral_values(decisions["watch_count"], "watch counts")
    high_counts = _require_integral_values(decisions["high_count"], "high counts")
    watch_overlaps = _require_integral_values(
        decisions["watch_overlap_count"], "watch overlap counts"
    )
    high_overlaps = _require_integral_values(
        decisions["high_overlap_count"], "high overlap counts"
    )
    watch_thresholds = decisions["watch_threshold"].to_numpy(dtype="float64")
    high_thresholds = decisions["high_threshold"].to_numpy(dtype="float64")
    if np.any(watch_thresholds > high_thresholds + 1e-12):
        raise AssertionError("decision thresholds are reversed")
    if np.any(watch_counts < high_counts):
        raise AssertionError("decision selection counts are not nested")

    baseline_pair = (
        float(DEFAULT_ANALYSIS_CONFIG.risk_watch_quantile),
        float(DEFAULT_ANALYSIS_CONFIG.risk_high_quantile),
    )
    baseline_index = expected_pairs.index(baseline_pair)
    baseline_watch_count = int(watch_counts[baseline_index])
    baseline_high_count = int(high_counts[baseline_index])
    baseline_risk = result.weight_scenario_summary.iloc[0]
    risk_min = float(baseline_risk["risk_min"])
    risk_max = float(baseline_risk["risk_max"])

    for index, (watch_quantile, high_quantile) in enumerate(expected_pairs):
        minimum_watch = result.input_rows - math.ceil(
            watch_quantile * (result.input_rows - 1)
        )
        minimum_high = result.input_rows - math.ceil(
            high_quantile * (result.input_rows - 1)
        )
        if not minimum_watch <= int(watch_counts[index]) <= result.input_rows:
            raise AssertionError("watch count is incompatible with its quantile")
        if not minimum_high <= int(high_counts[index]) <= result.input_rows:
            raise AssertionError("high count is incompatible with its quantile")
        if not risk_min - 1e-12 <= watch_thresholds[index] <= risk_max + 1e-12:
            raise AssertionError("watch threshold is outside baseline score bounds")
        if not risk_min - 1e-12 <= high_thresholds[index] <= risk_max + 1e-12:
            raise AssertionError("high threshold is outside baseline score bounds")

        expected_watch_overlap = min(
            int(watch_counts[index]), baseline_watch_count
        )
        expected_high_overlap = min(int(high_counts[index]), baseline_high_count)
        if int(watch_overlaps[index]) != expected_watch_overlap:
            raise AssertionError("watch overlap count differs from nested-set identity")
        if int(high_overlaps[index]) != expected_high_overlap:
            raise AssertionError("high overlap count differs from nested-set identity")
        _assert_close(
            float(decisions.iloc[index]["watch_jaccard_vs_baseline"]),
            _jaccard_from_counts(
                int(watch_counts[index]),
                baseline_watch_count,
                expected_watch_overlap,
            ),
            "watch overlap count/Jaccard arithmetic",
        )
        _assert_close(
            float(decisions.iloc[index]["high_jaccard_vs_baseline"]),
            _jaccard_from_counts(
                int(high_counts[index]),
                baseline_high_count,
                expected_high_overlap,
            ),
            "high overlap count/Jaccard arithmetic",
        )

    for left in range(len(expected_pairs)):
        for right in range(left + 1, len(expected_pairs)):
            for field, quantile_index, thresholds, counts in (
                ("watch", 0, watch_thresholds, watch_counts),
                ("high", 1, high_thresholds, high_counts),
            ):
                left_quantile = expected_pairs[left][quantile_index]
                right_quantile = expected_pairs[right][quantile_index]
                if left_quantile == right_quantile:
                    _assert_close(
                        float(thresholds[left]),
                        float(thresholds[right]),
                        f"equal {field} quantile threshold",
                    )
                    if counts[left] != counts[right]:
                        raise AssertionError(f"equal {field} quantile counts differ")
                    continue
                low, high = (
                    (left, right)
                    if left_quantile < right_quantile
                    else (right, left)
                )
                if thresholds[low] > thresholds[high] + 1e-12:
                    raise AssertionError(f"{field} thresholds are not quantile ordered")
                if counts[low] < counts[high]:
                    raise AssertionError(f"{field} counts are not quantile ordered")


def _validate_equipment_tables(
    result: SensitivityResult,
    expected_scenario_ids: Sequence[str],
    expected_aliases: Sequence[str],
) -> None:
    equipment = result.equipment_scenario_ranks
    stability = result.equipment_rank_stability
    alias_count = result.equipment_alias_count
    expected_scenario_column = [
        scenario_id
        for scenario_id in expected_scenario_ids
        for _ in range(alias_count)
    ]
    if equipment["scenario_id"].tolist() != expected_scenario_column:
        raise AssertionError("equipment scenario identity or block order differs")
    if stability["equipment_alias"].tolist() != list(expected_aliases):
        raise AssertionError("equipment stability alias order differs")

    scenario_risk = result.weight_scenario_summary.set_index("scenario_id")
    expected_rank_vector = np.arange(1, alias_count + 1, dtype="int64")
    for scenario_index, scenario_id in enumerate(expected_scenario_ids):
        start = scenario_index * alias_count
        block = equipment.iloc[start : start + alias_count]
        if set(block["equipment_alias"]) != set(expected_aliases):
            raise AssertionError("equipment aliases are not a scenario permutation")
        ranks = _require_integral_values(
            block["rank"], f"{scenario_id} equipment ranks"
        )
        if not np.array_equal(ranks, expected_rank_vector):
            raise AssertionError("equipment ranks are not an ordered permutation")
        if not np.allclose(
            block["tail_quantile"].to_numpy(dtype="float64"),
            float(result.config.equipment_tail_quantile),
            rtol=0,
            atol=1e-15,
        ):
            raise AssertionError("equipment tail quantiles differ from configuration")
        aliases = block["equipment_alias"].astype(str).tolist()
        scores = block["tail_mean_score"].to_numpy(dtype="float64")
        expected_order = [
            alias
            for alias, _ in sorted(
                zip(aliases, scores, strict=True),
                key=lambda item: (-item[1], item[0]),
            )
        ]
        if aliases != expected_order:
            raise AssertionError("equipment score/rank order differs")
        risk_min = float(scenario_risk.loc[scenario_id, "risk_min"])
        risk_max = float(scenario_risk.loc[scenario_id, "risk_max"])
        if np.any(scores < risk_min - 1e-12) or np.any(scores > risk_max + 1e-12):
            raise AssertionError("equipment tail scores are outside scenario score bounds")

    integer_stability = {
        column: _require_integral_values(stability[column], column)
        for column in (
            "scenario_count",
            "baseline_rank",
            "best_rank",
            "worst_rank",
            "rank_range",
        )
    }
    for row_index, alias in enumerate(expected_aliases):
        rows = equipment.loc[equipment["equipment_alias"] == alias]
        if rows["scenario_id"].tolist() != list(expected_scenario_ids):
            raise AssertionError("equipment alias scenario order differs")
        ranks = rows["rank"].to_numpy(dtype="int64")
        scores = rows["tail_mean_score"].to_numpy(dtype="float64")
        baseline = rows.iloc[0]
        expected_integer_values = {
            "scenario_count": len(expected_scenario_ids),
            "baseline_rank": int(baseline["rank"]),
            "best_rank": int(ranks.min()),
            "worst_rank": int(ranks.max()),
            "rank_range": int(ranks.max() - ranks.min()),
        }
        for column, expected in expected_integer_values.items():
            if int(integer_stability[column][row_index]) != expected:
                raise AssertionError(f"equipment stability {column} differs")
        expected_float_values = {
            "mean_rank": float(ranks.mean()),
            "rank_std": float(ranks.std(ddof=0)),
            "baseline_tail_mean_score": float(baseline["tail_mean_score"]),
            "min_tail_mean_score": float(scores.min()),
            "max_tail_mean_score": float(scores.max()),
        }
        for column, expected in expected_float_values.items():
            _assert_close(
                float(stability.iloc[row_index][column]),
                expected,
                f"equipment stability {column}",
            )


def validate_sensitivity(result: SensitivityResult) -> None:
    """Fail closed when sensitivity tables, aliases, or baseline invariants differ."""

    if not isinstance(result, SensitivityResult):
        raise TypeError("result must be SensitivityResult")
    provenance = dict(result.provenance)
    expected_provenance_keys = {
        "schema_version",
        "generated_at_utc",
        "git",
        "source",
        "generator",
        "analysis_parameters",
        "runtime",
    }
    if set(provenance) != expected_provenance_keys:
        raise AssertionError("sensitivity provenance fields differ")
    if provenance["schema_version"] != 1:
        raise AssertionError("sensitivity provenance schema must be v1")
    generated_at = provenance["generated_at_utc"]
    if not isinstance(generated_at, str) or not generated_at.endswith("Z"):
        raise AssertionError("sensitivity provenance timestamp must be UTC")
    expected_source = {
        "file_name": result.scored_artifact["path"],
        "size_bytes": result.scored_artifact["bytes"],
        "sha256": result.scored_artifact["sha256"],
    }
    if provenance["source"] != expected_source:
        raise AssertionError("sensitivity provenance source differs")
    if provenance["generator"] != _expected_provenance_generator():
        raise AssertionError("sensitivity provenance generator differs")
    if provenance["analysis_parameters"] != result.config.to_dict():
        raise AssertionError("sensitivity provenance parameters differ")
    git_state = provenance["git"]
    if not isinstance(git_state, dict) or set(git_state) != {
        "available",
        "commit_sha",
        "dirty",
    }:
        raise AssertionError("sensitivity Git provenance differs")
    runtime = provenance["runtime"]
    if (
        not isinstance(runtime, dict)
        or not isinstance(runtime.get("python"), str)
        or set(runtime.get("packages", {})) != {"numpy", "pandas"}
    ):
        raise AssertionError("sensitivity runtime provenance differs")
    if not isinstance(result.config, SensitivityConfig):
        raise AssertionError("sensitivity configuration type differs")
    if (
        isinstance(result.input_rows, bool)
        or not isinstance(result.input_rows, int)
        or result.input_rows <= 0
    ):
        raise AssertionError("sensitivity input row count must be positive")
    if (
        isinstance(result.equipment_alias_count, bool)
        or not isinstance(result.equipment_alias_count, int)
        or result.equipment_alias_count <= 0
        or result.equipment_alias_count > result.input_rows
    ):
        raise AssertionError("sensitivity equipment alias count differs")
    weights = result.weight_scenario_summary
    decisions = result.decision_threshold_summary
    equipment = result.equipment_scenario_ranks
    stability = result.equipment_rank_stability
    if tuple(weights.columns) != WEIGHT_SUMMARY_COLUMNS:
        raise AssertionError("weight scenario schema differs")
    if tuple(decisions.columns) != DECISION_SUMMARY_COLUMNS:
        raise AssertionError("decision scenario schema differs")
    if tuple(equipment.columns) != EQUIPMENT_SCENARIO_COLUMNS:
        raise AssertionError("equipment scenario schema differs")
    if tuple(stability.columns) != EQUIPMENT_STABILITY_COLUMNS:
        raise AssertionError("equipment stability schema differs")
    expected_weight_scenarios = build_weight_scenarios(result.config)
    expected_scenario_count = len(expected_weight_scenarios)
    if len(weights) != expected_scenario_count:
        raise AssertionError("weight scenario count differs")
    if len(decisions) != len(result.config.decision_quantiles):
        raise AssertionError("decision scenario count differs")
    if len(stability) != result.equipment_alias_count:
        raise AssertionError("equipment stability count differs")
    if len(equipment) != expected_scenario_count * result.equipment_alias_count:
        raise AssertionError("equipment scenario rank count differs")
    expected_aliases = [
        f"EQ-{index:02d}" for index in range(1, result.equipment_alias_count + 1)
    ]
    if stability["equipment_alias"].tolist() != expected_aliases:
        raise AssertionError("equipment pseudonyms are not contiguous or output-local")
    if set(equipment["equipment_alias"]) != set(expected_aliases):
        raise AssertionError("equipment scenario aliases differ")

    numeric_frames = (
        weights.drop(columns=["scenario_id", "scenario_type", "changed_component"]),
        decisions.drop(columns=["scenario_id"]),
        equipment.drop(columns=["scenario_id", "equipment_alias"]),
        stability.drop(columns=["equipment_alias"]),
    )
    for frame in numeric_frames:
        if not np.isfinite(frame.to_numpy(dtype="float64")).all():
            raise AssertionError("sensitivity outputs contain non-finite values")
    for column in (
        "window_spearman_vs_baseline",
        "top_k_jaccard_vs_baseline",
        "top_1pct_jaccard_vs_baseline",
    ):
        if not weights[column].between(-1 if "spearman" in column else 0, 1).all():
            raise AssertionError(f"{column} is outside its valid range")
    for column in (
        "median_abs_normalized_rank_shift",
        "p95_abs_normalized_rank_shift",
    ):
        if not weights[column].between(0, 1).all():
            raise AssertionError(f"{column} is outside zero-to-one")
    for column in ("watch_jaccard_vs_baseline", "high_jaccard_vs_baseline"):
        if not decisions[column].between(0, 1).all():
            raise AssertionError(f"{column} is outside zero-to-one")
    expected_scenario_ids = _validate_weight_summary(
        result, expected_weight_scenarios
    )
    _validate_decision_summary(result)
    _validate_equipment_tables(result, expected_scenario_ids, expected_aliases)

    expected_report = _build_report(
        input_rows=result.input_rows,
        equipment_alias_count=result.equipment_alias_count,
        weights=weights,
        decisions=decisions,
        stability=stability,
        config=result.config,
    )
    if result.report_markdown != expected_report:
        raise AssertionError("sensitivity report differs from validated tables")
    required_caveats = (
        "순위 안정성",
        "false-positive",
        "PF·전압 임계값은 고정",
        "EQ-01",
        "익명화가 아니라",
        "저장소 문맥에서는 역연결 가능",
    )
    if any(fragment not in result.report_markdown for fragment in required_caveats):
        raise AssertionError("sensitivity report omits required interpretation limits")
    _require_sha256(result.scan_cache_fingerprint, "scan cache fingerprint")
    if tuple(result.export_tables()) != tuple(filename for filename, _ in EXPORT_TABLES):
        raise AssertionError("sensitivity export table order differs")
    try:
        normalized_integrity = _require_sha256(
            result.result_integrity_sha256, "result integrity SHA-256"
        )
    except ValueError as exc:
        raise AssertionError("sensitivity result integrity SHA-256 is malformed") from exc
    current_integrity = _canonical_result_integrity_sha256(
        _result_integrity_context(
            config=result.config,
            input_rows=result.input_rows,
            equipment_alias_count=result.equipment_alias_count,
            scan_cache_fingerprint=result.scan_cache_fingerprint,
            analysis_code_version=result.analysis_code_version,
            analysis_config=result.analysis_config,
            unit_config=result.unit_config,
            raw_source=result.raw_source,
            scored_artifact=result.scored_artifact,
            analysis_metadata_artifact=result.analysis_metadata_artifact,
            provenance=result.provenance,
        ),
        tuple(result.export_tables().items()),
        result.report_markdown,
    )
    if (
        normalized_integrity != result.result_integrity_sha256
        or current_integrity != normalized_integrity
    ):
        raise AssertionError("sensitivity result integrity SHA-256 differs")


def _fsync_directory(directory: Path) -> None:
    try:
        descriptor = os.open(directory, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(descriptor)
    except OSError:
        pass
    finally:
        os.close(descriptor)


def _atomic_write_csv(frame: pd.DataFrame, destination: Path) -> dict[str, Any]:
    destination.parent.mkdir(parents=True, exist_ok=True)
    handle = tempfile.NamedTemporaryFile(
        mode="wb",
        prefix=f".{destination.name}.",
        suffix=".tmp",
        dir=destination.parent,
        delete=False,
    )
    temporary = Path(handle.name)
    handle.close()
    try:
        frame.to_csv(temporary, index=False, float_format="%.12g")
        with temporary.open("rb") as stream:
            os.fsync(stream.fileno())
        os.replace(temporary, destination)
        _fsync_directory(destination.parent)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise
    return _hash_artifact(destination, include_rows=True)


def _atomic_write_text(text: str, destination: Path) -> dict[str, Any]:
    destination.parent.mkdir(parents=True, exist_ok=True)
    handle = tempfile.NamedTemporaryFile(
        mode="w",
        encoding="utf-8",
        prefix=f".{destination.name}.",
        suffix=".tmp",
        dir=destination.parent,
        delete=False,
    )
    temporary = Path(handle.name)
    try:
        handle.write(text)
        if not text.endswith("\n"):
            handle.write("\n")
        handle.flush()
        os.fsync(handle.fileno())
        handle.close()
        os.replace(temporary, destination)
        _fsync_directory(destination.parent)
    except BaseException:
        try:
            handle.close()
        finally:
            temporary.unlink(missing_ok=True)
        raise
    return _hash_artifact(destination, include_rows=False)


def _atomic_write_json(payload: Mapping[str, Any], destination: Path) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    handle = tempfile.NamedTemporaryFile(
        mode="w",
        encoding="utf-8",
        prefix=f".{destination.name}.",
        suffix=".tmp",
        dir=destination.parent,
        delete=False,
    )
    temporary = Path(handle.name)
    try:
        json.dump(
            payload,
            handle,
            ensure_ascii=False,
            indent=2,
            sort_keys=True,
            allow_nan=False,
        )
        handle.write("\n")
        handle.flush()
        os.fsync(handle.fileno())
        handle.close()
        os.replace(temporary, destination)
        _fsync_directory(destination.parent)
    except BaseException:
        try:
            handle.close()
        finally:
            temporary.unlink(missing_ok=True)
        raise


@contextmanager
def _sensitivity_output_lock(output_dir: Path) -> Iterator[None]:
    output_dir.mkdir(parents=True, exist_ok=True)
    lock_path = output_dir / SENSITIVITY_LOCK_NAME
    with lock_path.open("a+b") as stream:
        fcntl.flock(stream.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(stream.fileno(), fcntl.LOCK_UN)


def _verify_result_source_current(
    result: SensitivityResult,
    paths: SensitivityPaths,
) -> None:
    """Reject a stale result before it can become the last committed writer."""

    current_metadata = _hash_artifact(
        paths.analysis_metadata_path, include_rows=False
    )
    if current_metadata != dict(result.analysis_metadata_artifact):
        raise RuntimeError("analysis metadata changed during sensitivity analysis")
    current_scored = _hash_artifact(paths.scored_windows_path, include_rows=True)
    if current_scored != dict(result.scored_artifact):
        raise RuntimeError("scored-window source changed during sensitivity analysis")


def _export_sensitivity_current_source(
    result: SensitivityResult,
    paths: SensitivityPaths,
) -> dict[str, dict[str, Any]]:
    """Commit tables/report after the caller has pinned the analysis generation."""

    if not isinstance(result, SensitivityResult):
        raise TypeError("result must be SensitivityResult")
    if not isinstance(paths, SensitivityPaths):
        raise TypeError("paths must be SensitivityPaths")
    validate_sensitivity(result)
    with _sensitivity_output_lock(paths.output_dir):
        paths.metadata_path.unlink(missing_ok=True)
        _fsync_directory(paths.output_dir)
        records: dict[str, dict[str, Any]] = {}
        for filename, frame in result.export_tables().items():
            records[filename] = _atomic_write_csv(frame, paths.output_dir / filename)
        records[SENSITIVITY_REPORT_NAME] = _atomic_write_text(
            result.report_markdown, paths.output_dir / SENSITIVITY_REPORT_NAME
        )

        methods = {
            "baseline_score": "sum(normalized_weight * clipped_component)",
            "equipment_score": "mean of scores at or above within-equipment configured tail quantile",
            "rank_method": "average ranks for Spearman",
            "rank_shift": "absolute average-rank displacement divided by max(rows-1, 1)",
            "scenario_grid": "one-at-a-time multiplier with sum-to-one renormalization plus optional equal-weight stress",
            "tie_break": "score descending, equipment alias ascending, window_start ascending",
            "top_set_overlap": "intersection count and intersection-over-union Jaccard",
            "raw_scan_threshold_sensitivity": False,
            "frozen_scan_thresholds": dict(result.analysis_config["scan_contract"])[
                "thresholds"
            ],
        }
        privacy = {
            "equipment_alias_strategy": "sorted-private-name-to-EQ-index",
            "equipment_alias_count": result.equipment_alias_count,
            "alias_scope": "output-local pseudonymization",
            "anonymous_or_linkage_safe": False,
            "exports_raw_equipment_names": False,
            "exports_window_timestamps": False,
            "repository_context_linkability": True,
            "public_release_safe": False,
        }
        sensitivity_fingerprint = _canonical_fingerprint(
            {
                "schema_version": SENSITIVITY_SCHEMA_VERSION,
                "code_version": SENSITIVITY_CODE_VERSION,
                "generator_code_sha256": result.provenance["generator"][
                    "code_sha256"
                ],
                "runtime": result.provenance["runtime"],
                "source": {
                    "analysis_code_version": result.analysis_code_version,
                    "raw_source_sha256": result.raw_source["sha256"],
                    "scan_cache_fingerprint": result.scan_cache_fingerprint,
                    "scored_windows_sha256": result.scored_artifact["sha256"],
                },
                "analysis_config": dict(result.analysis_config),
                "unit_config": dict(result.unit_config),
                "config": result.config.to_dict(),
                "methods": methods,
                "privacy": privacy,
            }
        )

        metadata = {
            "schema_version": SENSITIVITY_SCHEMA_VERSION,
            "sensitivity_code_version": SENSITIVITY_CODE_VERSION,
            "generated_at_utc": result.provenance["generated_at_utc"],
            "provenance": dict(result.provenance),
            "upstream": {
                "analysis_code_version": result.analysis_code_version,
                "analysis_config": dict(result.analysis_config),
                "analysis_metadata": dict(result.analysis_metadata_artifact),
                "raw_source": dict(result.raw_source),
                "scan_cache_fingerprint": result.scan_cache_fingerprint,
                "scored_windows": dict(result.scored_artifact),
                "unit_config": dict(result.unit_config),
            },
            "config": result.config.to_dict(),
            "methods": methods,
            "privacy": privacy,
            "sensitivity_fingerprint": sensitivity_fingerprint,
            "interpretation": {
                "scope": "label-free ranking stability",
                "caveat": CAVEAT,
                "upstream_measurement_thresholds_varied": False,
            },
            "results": {
                "input_rows": result.input_rows,
                "weight_scenarios": len(result.weight_scenario_summary),
                "decision_scenarios": len(result.decision_threshold_summary),
                "equipment_aliases": result.equipment_alias_count,
                "minimum_nonbaseline_spearman": float(
                    result.weight_scenario_summary.loc[
                        result.weight_scenario_summary["scenario_id"] != "baseline",
                        "window_spearman_vs_baseline",
                    ].min()
                ),
                "minimum_nonbaseline_top_k_jaccard": float(
                    result.weight_scenario_summary.loc[
                        result.weight_scenario_summary["scenario_id"] != "baseline",
                        "top_k_jaccard_vs_baseline",
                    ].min()
                ),
                "minimum_local_weight_spearman": float(
                    result.weight_scenario_summary.loc[
                        result.weight_scenario_summary["scenario_type"]
                        == "local_weight",
                        "window_spearman_vs_baseline",
                    ].min()
                ),
                "minimum_local_weight_top_k_jaccard": float(
                    result.weight_scenario_summary.loc[
                        result.weight_scenario_summary["scenario_type"]
                        == "local_weight",
                        "top_k_jaccard_vs_baseline",
                    ].min()
                ),
                "minimum_local_weight_top_1pct_jaccard": float(
                    result.weight_scenario_summary.loc[
                        result.weight_scenario_summary["scenario_type"]
                        == "local_weight",
                        "top_1pct_jaccard_vs_baseline",
                    ].min()
                ),
                "maximum_local_weight_p95_normalized_rank_shift": float(
                    result.weight_scenario_summary.loc[
                        result.weight_scenario_summary["scenario_type"]
                        == "local_weight",
                        "p95_abs_normalized_rank_shift",
                    ].max()
                ),
                "maximum_equipment_rank_range": int(
                    result.equipment_rank_stability["rank_range"].max()
                ),
            },
            "artifacts": records,
        }
        _atomic_write_json(metadata, paths.metadata_path)
        return records


def export_sensitivity(
    result: SensitivityResult,
    paths: SensitivityPaths,
) -> dict[str, dict[str, Any]]:
    """Revalidate the source under SH, then commit metadata last under EX."""

    if not isinstance(result, SensitivityResult):
        raise TypeError("result must be SensitivityResult")
    if not isinstance(paths, SensitivityPaths):
        raise TypeError("paths must be SensitivityPaths")
    validate_sensitivity(result)
    # Global lock order is analysis SH -> sensitivity EX. The analysis writer
    # never takes the sensitivity lock, so this prevents stale-last-writer
    # commits without introducing a lock cycle.
    with _analysis_source_lock(paths):
        _verify_result_source_current(result, paths)
        return _export_sensitivity_current_source(result, paths)


def run_sensitivity(
    paths: SensitivityPaths,
    config: SensitivityConfig = DEFAULT_SENSITIVITY_CONFIG,
) -> SensitivityResult:
    """Verify canonical input, analyze stability, and commit bounded outputs."""

    with _analysis_source_lock(paths):
        sensitivity_input = _load_sensitivity_input_unlocked(paths, config)
        provenance = build_provenance(
            data_path=paths.scored_windows_path,
            known_data_sha256=str(sensitivity_input.scored_artifact["sha256"]),
            code_paths=SENSITIVITY_CODE_PATHS,
            code_version=SENSITIVITY_CODE_VERSION,
            analysis_parameters=config.to_dict(),
            runtime_packages={"numpy": "numpy", "pandas": "pandas"},
            repository_path=Path(__file__).resolve().parent,
        )
    result = analyze_sensitivity(
        sensitivity_input,
        config,
        provenance=provenance,
    )
    export_sensitivity(result, paths)
    return result


def _cli_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Evaluate label-free component-weight and decision-quantile ranking "
            "stability from the canonical scored-window artifact."
        )
    )
    parser.add_argument(
        "--scored-windows-path",
        type=Path,
        default=Path("rtu_efficiency_outputs/scored_15min_windows.csv"),
    )
    parser.add_argument(
        "--analysis-metadata-path",
        type=Path,
        default=Path("rtu_efficiency_outputs/analysis_metadata.json"),
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=Path("rtu_sensitivity_outputs"),
    )
    return parser


def cli(argv: Sequence[str] | None = None) -> int:
    """Run the sensitivity analysis and emit one direct-identifier-free JSON line."""

    args = _cli_parser().parse_args(None if argv is None else list(argv))
    paths = SensitivityPaths(
        scored_windows_path=args.scored_windows_path,
        analysis_metadata_path=args.analysis_metadata_path,
        output_dir=args.output_dir,
    )
    result = run_sensitivity(paths)
    summary = {
        "artifacts": len(result.export_tables()) + 1,
        "decision_scenarios": len(result.decision_threshold_summary),
        "equipment_aliases": result.equipment_alias_count,
        "input_rows": result.input_rows,
        "scan_cache_fingerprint": result.scan_cache_fingerprint,
        "sensitivity_code_version": SENSITIVITY_CODE_VERSION,
        "sensitivity_schema_version": SENSITIVITY_SCHEMA_VERSION,
        "weight_scenarios": len(result.weight_scenario_summary),
    }
    print(json.dumps(summary, ensure_ascii=False, sort_keys=True, allow_nan=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(cli())
