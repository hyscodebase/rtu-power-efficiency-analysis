"""Pure post-scan calculations for the detailed RTU analysis.

This module owns the cache-to-tables boundary.  It is import-safe and has no
Notebook, IPython, plotting, or display dependency.  Scan cadence and coverage
are read from the committed scan metadata and checked against the immutable
analysis contract before they are used.
"""

from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import math
import os
import sys
import tempfile
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from types import MappingProxyType
from typing import Any, Mapping

import numpy as np
import pandas as pd

from rtu_efficiency import ANOMALY_COLUMNS
from rtu_efficiency_scan import (
    DEFAULT_SCAN_CONFIG,
    LINE_VOLTAGES,
    MODULE_COL,
    PHASE_CURRENTS,
    PHASE_VOLTAGES,
    POWER_COL,
    REACTIVE_COL,
    ScanConfig,
    ScanPaths,
    ScanResult,
    load_or_scan,
)
from rtu_provenance import collect_git_state, collect_runtime_versions, sha256_file
from rtu_units import (
    UnitConfig,
    assert_meter_integral_consistency,
    meter_integral_record,
)


ANALYSIS_SCHEMA_VERSION = 1
ANALYSIS_CODE_VERSION = "rtu-efficiency-post-scan-v1"
ANALYSIS_METADATA_NAME = "analysis_metadata.json"
ANALYSIS_LOCK_NAME = ".analysis.lock"

NUMERIC_PROFILE_COLUMNS = (
    POWER_COL,
    REACTIVE_COL,
    "mean_phase_voltage",
    "mean_current",
    "pf_vi_weighted_pct",
    "pf_pq_pct",
    "pf_gap_pct_point",
    "current_unbalance_pct",
    "line_voltage_unbalance_pct",
    "i2_loss_proxy_pct",
    "power_to_mean_vi_ratio",
)
ANOMALY_RUN_COLUMNS = (
    MODULE_COL,
    "start",
    "end",
    "rows",
    "active_power_mean",
    "pf_mean",
    "phase_voltage_mean",
    "event_type",
    "duration_seconds",
)
ANOMALY_RUN_SUMMARY_COLUMNS = (
    MODULE_COL,
    "event_type",
    "events",
    "anomaly_rows",
    "max_duration_seconds",
    "median_duration_seconds",
    "source_matched_rows",
    "source_cached_rows",
    "source_truncated",
)
MONTHLY_COLUMNS = (
    MODULE_COL,
    "month",
    "total_rows",
    "low_pf_rows",
    "low_voltage_rows",
    "low_pf_exposure_pct",
    "low_voltage_exposure_pct",
)

EXPORT_TABLE_FIELDS = (
    ("anomaly_runs.csv", "anomaly_runs"),
    ("monthly_anomaly_exposure.csv", "monthly_anomaly_exposure"),
    ("scored_15min_windows.csv", "scored_windows"),
    ("top_risk_windows.csv", "top_risk_export"),
    ("top_relative_excess_windows.csv", "top_relative_excess_windows"),
    ("persistent_15min_episodes.csv", "persistent_episodes"),
    ("daily_equipment_metrics.csv", "daily_equipment_metrics"),
    ("early_vs_late_30day.csv", "early_vs_late_30day"),
    ("module_diagnostic_summary.csv", "module_diagnostic_summary"),
    ("anomaly_run_summary.csv", "anomaly_run_summary"),
    ("meter_consistency_summary.csv", "meter_consistency_summary"),
)


@dataclass(frozen=True)
class ScanAnalysisContract:
    """Scan semantics expected by an :class:`AnalysisConfig`."""

    window_minutes: int
    expected_interval_seconds: int
    min_window_coverage: float
    thresholds: tuple[tuple[str, float], ...]

    @classmethod
    def from_scan_config(cls, config: ScanConfig) -> "ScanAnalysisContract":
        if not isinstance(config, ScanConfig):
            raise TypeError("config must be a ScanConfig")
        return cls(
            window_minutes=config.window_minutes,
            expected_interval_seconds=config.expected_interval_seconds,
            min_window_coverage=float(config.min_window_coverage),
            thresholds=tuple(sorted(config.thresholds.to_dict().items())),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "window_minutes": self.window_minutes,
            "expected_interval_seconds": self.expected_interval_seconds,
            "min_window_coverage": self.min_window_coverage,
            "thresholds": dict(self.thresholds),
        }


DEFAULT_COMPONENT_WEIGHTS = (
    ("load_z", 0.20),
    ("pf_z", 0.15),
    ("reactive_z", 0.10),
    ("current_imbalance_z", 0.10),
    ("voltage_imbalance_z", 0.05),
    ("i2_loss_z", 0.05),
    ("low_pf_exposure_score", 0.20),
    ("low_voltage_exposure_score", 0.15),
)


@dataclass(frozen=True)
class AnalysisConfig:
    """Immutable post-scan parameters and expected scan semantics."""

    scan_contract: ScanAnalysisContract | None = None
    profile_percentiles: tuple[float, ...] = (
        0.01,
        0.05,
        0.25,
        0.50,
        0.75,
        0.95,
        0.99,
    )
    load_deciles: int = 10
    mad_multiplier: float = 1.4826
    zero_scale_epsilon: float = 1e-12
    expected_load_scale: float = 2.0
    risk_watch_quantile: float = 0.95
    risk_high_quantile: float = 0.99
    top_window_count: int = 50
    reason_count: int = 2
    min_episode_windows: int = 2
    trend_days: int = 30
    meter_max_abs_error_pct: float = 0.1
    component_clip_min: float = 0.0
    component_clip_max: float = 6.0
    component_weights: tuple[tuple[str, float], ...] = DEFAULT_COMPONENT_WEIGHTS

    def __post_init__(self) -> None:
        for name in (
            "load_deciles",
            "top_window_count",
            "reason_count",
            "min_episode_windows",
            "trend_days",
        ):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
                raise ValueError(f"{name} must be a positive integer")
        for name in (
            "mad_multiplier",
            "zero_scale_epsilon",
            "expected_load_scale",
            "meter_max_abs_error_pct",
        ):
            value = float(getattr(self, name))
            if not math.isfinite(value) or value <= 0:
                raise ValueError(f"{name} must be finite and positive")
        for name in ("risk_watch_quantile", "risk_high_quantile"):
            value = float(getattr(self, name))
            if not 0 <= value <= 1:
                raise ValueError(f"{name} must be between zero and one")
        if self.risk_watch_quantile > self.risk_high_quantile:
            raise ValueError("watch quantile cannot exceed high-risk quantile")
        if not math.isfinite(float(self.component_clip_min)) or not math.isfinite(
            float(self.component_clip_max)
        ):
            raise ValueError("component clip bounds must be finite")
        if self.component_clip_min > self.component_clip_max:
            raise ValueError("component clip bounds are reversed")
        if not self.component_weights:
            raise ValueError("component_weights cannot be empty")
        component_names = tuple(name for name, _ in self.component_weights)
        canonical_names = tuple(name for name, _ in DEFAULT_COMPONENT_WEIGHTS)
        if len(component_names) != len(set(component_names)):
            raise ValueError("component weight names must be unique")
        if set(component_names) != set(canonical_names):
            raise ValueError("component weights must contain the canonical components")
        if any(
            not math.isfinite(float(weight)) or float(weight) < 0
            for _, weight in self.component_weights
        ):
            raise ValueError("component weights must be finite and non-negative")
        if not math.isclose(
            sum(weight for _, weight in self.component_weights),
            1.0,
            rel_tol=0,
            abs_tol=1e-12,
        ):
            raise ValueError("component_weights must sum to one")

    @classmethod
    def from_scan_config(cls, config: ScanConfig, **overrides: Any) -> "AnalysisConfig":
        return cls(
            scan_contract=ScanAnalysisContract.from_scan_config(config),
            **overrides,
        )

    def to_dict(self) -> dict[str, Any]:
        payload = asdict(self)
        if self.scan_contract is not None:
            payload["scan_contract"] = self.scan_contract.to_dict()
        payload["component_weights"] = dict(self.component_weights)
        return payload


DEFAULT_ANALYSIS_CONFIG = AnalysisConfig.from_scan_config(DEFAULT_SCAN_CONFIG)


@dataclass(frozen=True)
class EfficiencyAnalysisResult:
    """All pure post-scan tables, scalar choices, and narrative output."""

    config: AnalysisConfig
    unit_config: UnitConfig
    scan_contract: ScanAnalysisContract
    scan_fingerprint: str
    scan_cache_artifacts: Mapping[str, Mapping[str, Any]]
    scan_provenance: Mapping[str, Any]
    module_coverage: pd.DataFrame
    missing_table: pd.DataFrame
    quality_table: pd.DataFrame
    time_summary: pd.DataFrame
    sample_profile: pd.DataFrame
    meter_consistency_summary: pd.DataFrame
    energy_summary: pd.DataFrame
    module_diagnostic_summary: pd.DataFrame
    anomaly_runs: pd.DataFrame
    anomaly_run_summary: pd.DataFrame
    monthly_anomaly_exposure: pd.DataFrame
    scored_windows: pd.DataFrame
    top_risk_windows: pd.DataFrame
    top_risk_export: pd.DataFrame
    top_relative_excess_windows: pd.DataFrame
    persistent_episodes: pd.DataFrame
    daily_equipment_metrics: pd.DataFrame
    complete_daily_metrics: pd.DataFrame
    early_vs_late_30day: pd.DataFrame
    fleet_daily: pd.DataFrame
    risk_p95: float
    risk_p99: float
    expected_power_display_col: str
    relative_excess_power_display_col: str
    relative_excess_display_col: str
    energy_display_columns: tuple[str, ...]
    top_risk_columns: tuple[str, ...]
    result_markdown: str

    def export_tables(self) -> dict[str, pd.DataFrame]:
        return {
            filename: getattr(self, field_name)
            for filename, field_name in EXPORT_TABLE_FIELDS
        }


def _require_columns(frame: pd.DataFrame, columns: tuple[str, ...], label: str) -> None:
    missing = [column for column in columns if column not in frame.columns]
    if missing:
        raise ValueError(f"{label} is missing columns: {missing}")


def scan_contract_from_metadata(metadata: Mapping[str, Any]) -> ScanAnalysisContract:
    """Read cadence/window semantics from metadata and reject split-brain copies."""

    try:
        manifest_config = metadata["cache_manifest"]["analysis_config"]
        thresholds = manifest_config["thresholds"]
        contract = ScanAnalysisContract(
            window_minutes=int(manifest_config["window_minutes"]),
            expected_interval_seconds=int(
                manifest_config["expected_interval_seconds"]
            ),
            min_window_coverage=float(manifest_config["min_window_coverage"]),
            thresholds=tuple(
                sorted((str(key), float(value)) for key, value in thresholds.items())
            ),
        )
        integration = metadata["power_integration"]
        if not (
            metadata["window_minutes"] == contract.window_minutes
            and metadata["expected_interval_seconds"]
            == contract.expected_interval_seconds
            and integration["expected_interval_seconds"]
            == contract.expected_interval_seconds
            and integration["axis"] == "localtime"
            and integration["method"] == "left_rectangle"
            and integration["cadence_policy"] == "exact_only"
        ):
            raise ValueError("scan metadata contains inconsistent time semantics")
    except (KeyError, TypeError, ValueError, AttributeError) as error:
        if isinstance(error, ValueError) and str(error).startswith("scan metadata"):
            raise
        raise ValueError("scan metadata lacks a valid analysis contract") from error
    if contract.window_minutes <= 0 or contract.expected_interval_seconds <= 0:
        raise ValueError("scan cadence and window must be positive")
    if not 0 <= contract.min_window_coverage <= 1:
        raise ValueError("scan min_window_coverage must be between zero and one")
    return contract


def _validate_scan_contract(
    scan_result: ScanResult,
    config: AnalysisConfig,
) -> ScanAnalysisContract:
    if not isinstance(scan_result, ScanResult):
        raise TypeError("scan_result must be a ScanResult")
    if not isinstance(config, AnalysisConfig):
        raise TypeError("config must be an AnalysisConfig")
    contract = scan_contract_from_metadata(scan_result.metadata)
    if config.scan_contract is not None and contract != config.scan_contract:
        raise ValueError(
            "analysis config does not match the committed scan window/cadence contract"
        )
    expected_valid = (
        scan_result.windows.loc[
            scan_result.windows["coverage"] >= contract.min_window_coverage
        ]
        .sort_values([MODULE_COL, "window_start"])
        .reset_index(drop=True)
    )
    actual_keys = scan_result.valid_windows[
        [MODULE_COL, "bucket_code", "window_start"]
    ].reset_index(drop=True)
    expected_keys = expected_valid[
        [MODULE_COL, "bucket_code", "window_start"]
    ].reset_index(drop=True)
    if not actual_keys.equals(expected_keys):
        raise ValueError("scan_result.valid_windows does not match scan metadata coverage")
    return contract


def build_inventory_tables(
    scan_result: ScanResult,
) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    """Build coverage, missingness, quality, and time summary tables."""

    metadata = scan_result.metadata
    module_coverage = pd.DataFrame(
        [
            {MODULE_COL: module, "rows": rows}
            for module, rows in metadata["module_counts"].items()
        ]
    )
    module_coverage["share_pct"] = (
        module_coverage["rows"] / metadata["rows"] * 100
    )
    module_coverage["equipment_id"] = (
        module_coverage[MODULE_COL].astype("string").str.split("(", regex=False).str[0]
    )

    missing_table = pd.DataFrame(
        {
            "column": list(metadata["missing_counts"]),
            "missing": list(metadata["missing_counts"].values()),
        }
    )
    missing_table["missing_pct"] = (
        missing_table["missing"] / metadata["rows"] * 100
    )

    quality_table = pd.DataFrame(
        [
            {
                "check": key,
                "rows": value,
                "pct_of_all": value / metadata["rows"] * 100,
            }
            for key, value in metadata["quality_counts"].items()
        ]
    ).sort_values("rows", ascending=False)
    time_summary = pd.DataFrame(
        {
            "metric": [
                "localtime start",
                "localtime end",
                "timestamp non-increasing steps",
                "duplicate key excess rows (estimated)",
                "rows belonging to duplicated key groups (estimated)",
            ],
            "value": [
                scan_result.valid_windows["window_start"].min(),
                scan_result.windows["window_start"].max(),
                metadata["quality_counts"].get(
                    "timestamp_non_increasing_steps", 0
                ),
                metadata["timestamp_duplicate_key_excess_estimate"],
                metadata["timestamp_duplicate_rows_in_groups_estimate"],
            ],
        }
    )
    return module_coverage, missing_table, quality_table, time_summary


def build_sample_profile(
    sample: pd.DataFrame,
    config: AnalysisConfig = DEFAULT_ANALYSIS_CONFIG,
) -> pd.DataFrame:
    _require_columns(sample, NUMERIC_PROFILE_COLUMNS, "sample")
    return sample[list(NUMERIC_PROFILE_COLUMNS)].describe(
        percentiles=list(config.profile_percentiles)
    ).T


def build_meter_consistency_summary(sample: pd.DataFrame) -> pd.DataFrame:
    """Reproduce the no-intercept meter consistency diagnostics safely."""

    required = (
        *PHASE_VOLTAGES,
        *PHASE_CURRENTS,
        POWER_COL,
        "pf_vi_weighted_pct",
        "pf_pq_pct",
        "pf_gap_pct_point",
        "power_to_mean_vi_ratio",
    )
    _require_columns(sample, required, "sample")
    x = (
        sample[PHASE_VOLTAGES].to_numpy(dtype="float64")
        * sample[PHASE_CURRENTS].to_numpy(dtype="float64")
    ).mean(axis=1)
    y = sample[POWER_COL].to_numpy(dtype="float64")
    x_denominator = float(np.dot(x, x))
    generation_coef = (
        float(np.dot(x, y) / x_denominator)
        if x_denominator > 0 and math.isfinite(x_denominator)
        else math.nan
    )
    y_denominator = float(np.square(y - y.mean()).sum()) if len(y) else math.nan
    generation_pred = generation_coef * x
    generation_r2 = (
        float(1 - np.square(y - generation_pred).sum() / y_denominator)
        if y_denominator > 0
        and math.isfinite(y_denominator)
        and math.isfinite(generation_coef)
        else math.nan
    )
    return pd.DataFrame(
        {
            "metric": [
                "mean VI-weighted phase PF (%)",
                "mean P/Q PF (%)",
                "mean absolute PF gap (pp)",
                "share with PF gap > 5pp (%)",
                "P ~ coef * mean(VI): coefficient",
                "P ~ coef * mean(VI): R-squared",
                "mean P/mean(VI) ratio",
                "std P/mean(VI) ratio",
            ],
            "value": [
                sample["pf_vi_weighted_pct"].mean(),
                sample["pf_pq_pct"].mean(),
                sample["pf_gap_pct_point"].mean(),
                (sample["pf_gap_pct_point"] > 5).mean() * 100,
                generation_coef,
                generation_r2,
                sample["power_to_mean_vi_ratio"].mean(),
                sample["power_to_mean_vi_ratio"].std(),
            ],
        }
    )


def build_module_diagnostic_summary(
    windows: pd.DataFrame,
    metadata: Mapping[str, Any],
    unit_config: UnitConfig,
) -> tuple[pd.DataFrame, pd.DataFrame, tuple[str, ...]]:
    """Build all-window equipment summaries and unit-gated energy diagnostics."""

    grouped = windows.groupby(MODULE_COL, observed=True)
    module_summary = grouped.agg(
        rows=("rows", "sum"),
        active_power_mean=("active_power_sum", "sum"),
        pf_vi_weighted_mean=("pf_vi_weighted_sum", "sum"),
        pf_pq_mean=("pf_pq_sum", "sum"),
        current_unbalance_mean=("current_unbalance_sum", "sum"),
        line_voltage_unbalance_mean=("line_voltage_unbalance_sum", "sum"),
        i2_loss_proxy_mean=("i2_loss_proxy_sum", "sum"),
        low_pf_rows=("low_pf_count", "sum"),
        low_voltage_rows=("low_voltage_count", "sum"),
        severe_voltage_rows=("severe_voltage_count", "sum"),
    ).reset_index()
    for column in (
        "active_power_mean",
        "pf_vi_weighted_mean",
        "pf_pq_mean",
        "current_unbalance_mean",
        "line_voltage_unbalance_mean",
        "i2_loss_proxy_mean",
    ):
        module_summary[column] = module_summary[column] / module_summary["rows"]
    module_summary["low_pf_exposure_pct"] = (
        module_summary["low_pf_rows"] / module_summary["rows"] * 100
    )
    module_summary["low_voltage_exposure_pct"] = (
        module_summary["low_voltage_rows"] / module_summary["rows"] * 100
    )
    module_summary["severe_voltage_exposure_pct"] = (
        module_summary["severe_voltage_rows"] / module_summary["rows"] * 100
    )

    energy_rows: list[dict[str, Any]] = []
    for module, values in metadata["module_energy"].items():
        comparison = meter_integral_record(
            counter_native_delta=values["counter_energy_native_delta"],
            integrated_power_native_hours=values[
                "integrated_active_power_native_hours"
            ],
            config=unit_config,
        )
        energy_rows.append({MODULE_COL: module, **values, **comparison})
    energy_summary = pd.DataFrame(energy_rows)
    if unit_config.meter_integral_comparison_enabled:
        energy_display_columns = (
            "counter_energy_kwh",
            "integrated_energy_kwh",
            "relative_error_pct",
        )
    else:
        energy_display_columns = (
            "counter_energy_native_delta",
            "integrated_active_power_native_hours",
            "meter_integral_comparison_enabled",
        )
    module_summary = module_summary.merge(
        energy_summary[[MODULE_COL, *energy_display_columns]],
        on=MODULE_COL,
        how="left",
    )
    module_summary["diagnostic_exposure_pct"] = (
        module_summary["low_pf_exposure_pct"]
        + module_summary["low_voltage_exposure_pct"]
    )
    module_summary = module_summary.sort_values(
        ["diagnostic_exposure_pct", "pf_vi_weighted_mean"],
        ascending=[False, True],
    ).reset_index(drop=True)
    return module_summary, energy_summary, energy_display_columns


def extract_anomaly_runs(
    anomaly_frame: pd.DataFrame,
    flag_col: str,
    event_name: str,
    *,
    expected_interval_seconds: int,
) -> pd.DataFrame:
    """Extract exact-cadence runs with a schema-stable zero-row result."""

    _require_columns(
        anomaly_frame,
        (
            MODULE_COL,
            "local_datetime",
            POWER_COL,
            "pf_mean_pct",
            "mean_phase_voltage",
            flag_col,
        ),
        "anomaly_frame",
    )
    flagged = anomaly_frame.loc[anomaly_frame[flag_col].fillna(False)].copy()
    if flagged.empty:
        return pd.DataFrame(columns=list(ANOMALY_RUN_COLUMNS))
    flagged = flagged.sort_values([MODULE_COL, "local_datetime"])
    gap = flagged.groupby(MODULE_COL, observed=True)["local_datetime"].diff()
    new_run = gap.ne(pd.Timedelta(seconds=expected_interval_seconds)) | gap.isna()
    flagged["run_id"] = new_run.groupby(
        flagged[MODULE_COL], observed=True
    ).cumsum()
    runs = (
        flagged.groupby([MODULE_COL, "run_id"], observed=True)
        .agg(
            start=("local_datetime", "min"),
            end=("local_datetime", "max"),
            rows=("local_datetime", "size"),
            active_power_mean=(POWER_COL, "mean"),
            pf_mean=("pf_mean_pct", "mean"),
            phase_voltage_mean=("mean_phase_voltage", "mean"),
        )
        .reset_index(drop=False)
    )
    runs["event_type"] = event_name
    runs["duration_seconds"] = runs["rows"] * expected_interval_seconds
    return runs.drop(columns="run_id")[list(ANOMALY_RUN_COLUMNS)]


def build_anomaly_run_tables(
    anomalies: pd.DataFrame,
    anomaly_cache_info: Mapping[str, Any],
    *,
    expected_interval_seconds: int,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Build row-run detail and cache-scope-aware summary tables."""

    anomaly_runs = pd.concat(
        [
            extract_anomaly_runs(
                anomalies,
                "low_pf_flag",
                "low_pf",
                expected_interval_seconds=expected_interval_seconds,
            ),
            extract_anomaly_runs(
                anomalies,
                "low_mean_voltage_flag",
                "low_mean_voltage",
                expected_interval_seconds=expected_interval_seconds,
            ),
            extract_anomaly_runs(
                anomalies,
                "severe_phase_voltage_flag",
                "severe_phase_voltage",
                expected_interval_seconds=expected_interval_seconds,
            ),
        ],
        ignore_index=True,
    )
    anomaly_runs = anomaly_runs.sort_values(
        ["duration_seconds", "rows"], ascending=False
    ).reset_index(drop=True)
    run_summary = (
        anomaly_runs.groupby([MODULE_COL, "event_type"], observed=True)
        .agg(
            events=("rows", "size"),
            anomaly_rows=("rows", "sum"),
            max_duration_seconds=("duration_seconds", "max"),
            median_duration_seconds=("duration_seconds", "median"),
        )
        .reset_index()
        .sort_values("anomaly_rows", ascending=False)
    )
    run_summary["source_matched_rows"] = anomaly_cache_info["matched_rows"]
    run_summary["source_cached_rows"] = anomaly_cache_info["cached_rows"]
    run_summary["source_truncated"] = anomaly_cache_info["truncated"]
    return (
        anomaly_runs.loc[:, list(ANOMALY_RUN_COLUMNS)],
        run_summary.loc[:, list(ANOMALY_RUN_SUMMARY_COLUMNS)],
    )


def build_monthly_anomaly_exposure(windows: pd.DataFrame) -> pd.DataFrame:
    """Compute exact monthly exposure from all windows, never the row cache."""

    monthly = (
        windows.assign(month=windows["window_start"].dt.to_period("M").astype(str))
        .groupby([MODULE_COL, "month"], observed=True)
        .agg(
            total_rows=("rows", "sum"),
            low_pf_rows=("low_pf_count", "sum"),
            low_voltage_rows=("low_voltage_count", "sum"),
        )
        .reset_index()
    )
    for column in ("low_pf_rows", "low_voltage_rows"):
        monthly[column] = monthly[column].astype("int64")
    monthly["low_pf_exposure_pct"] = (
        monthly["low_pf_rows"] / monthly["total_rows"] * 100
    )
    monthly["low_voltage_exposure_pct"] = (
        monthly["low_voltage_rows"] / monthly["total_rows"] * 100
    )
    return monthly.loc[:, list(MONTHLY_COLUMNS)]


ROBUST_Z_SPECS = (
    ("active_power_mean", (MODULE_COL, "hour_of_week"), "load", "high"),
    ("pf_vi_weighted_pct", (MODULE_COL, "load_decile"), "pf", "low"),
    ("reactive_ratio", (MODULE_COL, "load_decile"), "reactive", "high"),
    (
        "current_unbalance_pct",
        (MODULE_COL, "load_decile"),
        "current_imbalance",
        "high",
    ),
    (
        "line_voltage_unbalance_pct",
        (MODULE_COL, "load_decile"),
        "voltage_imbalance",
        "high",
    ),
    ("i2_loss_proxy_pct", (MODULE_COL, "load_decile"), "i2_loss", "high"),
)
REASON_COLUMNS = (
    ("low_pf_exposure_score", "low PF exposure"),
    ("low_voltage_exposure_score", "low voltage exposure"),
    ("load_z", "relative excess load"),
    ("pf_z", "low aggregated PF"),
    ("reactive_z", "high reactive ratio"),
    ("current_imbalance_z", "current imbalance"),
    ("voltage_imbalance_z", "line-voltage imbalance"),
    ("i2_loss_z", "I2 loss proxy"),
)


def add_robust_z(
    frame: pd.DataFrame,
    value_col: str,
    keys: tuple[str, ...],
    result_prefix: str,
    direction: str,
    config: AnalysisConfig = DEFAULT_ANALYSIS_CONFIG,
) -> pd.DataFrame:
    """Return a copy with the Notebook's median/MAD fallback z-score."""

    if direction not in {"high", "low"}:
        raise ValueError("direction must be 'high' or 'low'")
    _require_columns(frame, (value_col, *keys, MODULE_COL), "robust-z frame")
    out = frame.copy()
    result_columns = (
        f"{result_prefix}_baseline",
        f"{result_prefix}_scale",
        f"{result_prefix}_z",
    )
    if out.empty:
        for column in result_columns:
            out[column] = pd.Series(index=out.index, dtype="float64")
        return out

    grouped_values = out.groupby(list(keys), observed=True)[value_col]
    baseline = grouped_values.transform("median")
    absolute_deviation = (out[value_col] - baseline).abs()
    mad = absolute_deviation.groupby(
        [out[key] for key in keys], observed=True
    ).transform("median")
    module_baseline = out.groupby(MODULE_COL, observed=True)[value_col].transform(
        "median"
    )
    module_mad = (out[value_col] - module_baseline).abs().groupby(
        out[MODULE_COL], observed=True
    ).transform("median")
    global_scale = config.mad_multiplier * np.nanmedian(
        np.abs(out[value_col] - np.nanmedian(out[value_col]))
    )
    scale = config.mad_multiplier * mad
    scale = scale.mask(
        scale <= config.zero_scale_epsilon,
        config.mad_multiplier * module_mad,
    )
    scale = scale.mask(
        scale <= config.zero_scale_epsilon,
        global_scale if global_scale > 0 else 1.0,
    )
    raw_z = (out[value_col] - baseline) / scale
    if direction == "low":
        raw_z = -raw_z
    out[result_columns[0]] = baseline
    out[result_columns[1]] = scale
    out[result_columns[2]] = (
        raw_z.replace([np.inf, -np.inf], np.nan).fillna(0)
    )
    return out


def _rank_first_deciles(values: pd.Series, deciles: int) -> pd.Series:
    if len(values) <= 1:
        return pd.Series(0, index=values.index, dtype="int8")
    try:
        result = pd.qcut(
            values.rank(method="first"),
            deciles,
            labels=False,
            duplicates="drop",
        )
        return result.fillna(0).astype("int8")
    except (ValueError, TypeError):
        return pd.Series(0, index=values.index, dtype="int8")


def _risk_reason(row: pd.Series, reason_count: int) -> str:
    ranked = sorted(
        (
            (label, max(float(row[column]), 0))
            for column, label in REASON_COLUMNS
        ),
        key=lambda item: item[1],
        reverse=True,
    )
    return ", ".join(label for label, value in ranked[:reason_count] if value > 0)


def score_valid_windows(
    valid_windows: pd.DataFrame,
    unit_config: UnitConfig,
    config: AnalysisConfig = DEFAULT_ANALYSIS_CONFIG,
) -> tuple[
    pd.DataFrame,
    pd.DataFrame,
    pd.DataFrame,
    float,
    float,
    str,
    str,
    str,
    tuple[str, ...],
]:
    """Score valid windows and return full/top tables plus display choices."""

    scored = valid_windows.copy()
    scored["hour_of_week"] = (
        scored["window_start"].dt.dayofweek * 24
        + scored["window_start"].dt.hour
    )
    if scored.empty:
        scored["load_decile"] = pd.Series(index=scored.index, dtype="int8")
    else:
        scored["load_decile"] = scored.groupby(
            MODULE_COL, observed=True
        )["active_power_mean"].transform(
            lambda values: _rank_first_deciles(values, config.load_deciles)
        ).astype("int8")

    for value_col, keys, result_prefix, direction in ROBUST_Z_SPECS:
        scored = add_robust_z(
            scored,
            value_col,
            keys,
            result_prefix,
            direction,
            config,
        )
    scored["low_pf_exposure_score"] = np.log1p(
        scored["low_pf_exposure_pct"]
    )
    scored["low_voltage_exposure_score"] = np.log1p(
        scored["low_voltage_exposure_pct"]
    )
    scored["diagnostic_risk_score"] = 0.0
    for component, weight in config.component_weights:
        scored["diagnostic_risk_score"] += weight * scored[component].clip(
            lower=config.component_clip_min,
            upper=config.component_clip_max,
        )
    scored["expected_active_power_upper_native"] = (
        scored["load_baseline"] + config.expected_load_scale * scored["load_scale"]
    )
    scored["relative_excess_active_power_native"] = (
        scored["active_power_mean"]
        - scored["expected_active_power_upper_native"]
    ).clip(lower=0)
    scored["relative_excess_active_power_time_native_hours"] = (
        scored["relative_excess_active_power_native"] * scored["duration_hours"]
    )
    if unit_config.units_confirmed:
        power_scale = float(unit_config.active_power_to_watts)
        scored["expected_power_w"] = (
            scored["expected_active_power_upper_native"] * power_scale
        )
        scored["relative_excess_power_w"] = (
            scored["relative_excess_active_power_native"] * power_scale
        )
        scored["relative_excess_energy_wh"] = (
            scored["relative_excess_active_power_time_native_hours"] * power_scale
        )
        expected_power_display_col = "expected_power_w"
        relative_excess_power_display_col = "relative_excess_power_w"
        relative_excess_display_col = "relative_excess_energy_wh"
    else:
        expected_power_display_col = "expected_active_power_upper_native"
        relative_excess_power_display_col = "relative_excess_active_power_native"
        relative_excess_display_col = (
            "relative_excess_active_power_time_native_hours"
        )

    risk_p95 = float(
        scored["diagnostic_risk_score"].quantile(config.risk_watch_quantile)
    )
    risk_p99 = float(
        scored["diagnostic_risk_score"].quantile(config.risk_high_quantile)
    )
    scored["watch_flag"] = scored["diagnostic_risk_score"] >= risk_p95
    scored["high_risk_flag"] = scored["diagnostic_risk_score"] >= risk_p99

    top_risk_windows = scored.nlargest(
        config.top_window_count, "diagnostic_risk_score"
    ).copy()
    top_risk_windows["main_reason"] = top_risk_windows.apply(
        _risk_reason, axis=1, reason_count=config.reason_count
    )
    top_excess_windows = scored.nlargest(
        config.top_window_count, relative_excess_display_col
    ).copy()
    top_risk_columns = (
        MODULE_COL,
        "window_start",
        "diagnostic_risk_score",
        "main_reason",
        "active_power_mean",
        relative_excess_display_col,
        "pf_vi_weighted_pct",
        "low_pf_exposure_pct",
        "mean_phase_voltage",
        "low_voltage_exposure_pct",
        "current_unbalance_pct",
        "line_voltage_unbalance_pct",
    )
    return (
        scored,
        top_risk_windows,
        top_excess_windows,
        risk_p95,
        risk_p99,
        expected_power_display_col,
        relative_excess_power_display_col,
        relative_excess_display_col,
        top_risk_columns,
    )


def build_persistent_episodes(
    scored: pd.DataFrame,
    *,
    window_minutes: int,
    relative_excess_display_col: str,
    config: AnalysisConfig = DEFAULT_ANALYSIS_CONFIG,
) -> pd.DataFrame:
    """Combine exactly adjacent watch windows into persistent episodes."""

    watch = scored.loc[scored["watch_flag"]].copy().sort_values(
        [MODULE_COL, "window_start"]
    )
    watch_gap = watch.groupby(MODULE_COL, observed=True)["window_start"].diff()
    watch["new_episode"] = (
        watch_gap.ne(pd.Timedelta(minutes=window_minutes)) | watch_gap.isna()
    )
    watch["episode_id"] = watch["new_episode"].groupby(
        watch[MODULE_COL], observed=True
    ).cumsum()
    aggregations = {
        "start": ("window_start", "min"),
        "last_window_start": ("window_start", "max"),
        "windows": ("window_start", "size"),
        "mean_risk": ("diagnostic_risk_score", "mean"),
        "max_risk": ("diagnostic_risk_score", "max"),
        relative_excess_display_col: (relative_excess_display_col, "sum"),
        "mean_pf": ("pf_vi_weighted_pct", "mean"),
        "low_pf_exposure_pct": ("low_pf_exposure_pct", "mean"),
        "low_voltage_exposure_pct": ("low_voltage_exposure_pct", "mean"),
    }
    persistent = (
        watch.groupby([MODULE_COL, "episode_id"], observed=True)
        .agg(**aggregations)
        .reset_index()
    )
    persistent["end"] = persistent["last_window_start"] + pd.Timedelta(
        minutes=window_minutes
    )
    persistent["duration_minutes"] = persistent["windows"] * window_minutes
    return (
        persistent.loc[persistent["windows"] >= config.min_episode_windows]
        .sort_values(
            ["max_risk", "duration_minutes"], ascending=False
        )
        .reset_index(drop=True)
    )


COMPARISON_METRICS = (
    "active_power_mean",
    "pf_vi_weighted_pct",
    "low_pf_exposure_pct",
    "low_voltage_exposure_pct",
)


def build_daily_trends(
    scored: pd.DataFrame,
    *,
    expected_interval_seconds: int,
    min_window_coverage: float,
    relative_excess_display_col: str,
    config: AnalysisConfig = DEFAULT_ANALYSIS_CONFIG,
) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    """Build daily, complete-day, early/late, and fleet-IQR tables."""

    daily_source = scored.copy()
    daily_source["date"] = daily_source["window_start"].dt.floor("D")
    aggregations = {
        "rows": ("rows", "sum"),
        "active_power_sum": ("active_power_sum", "sum"),
        "pf_sum": ("pf_vi_weighted_sum", "sum"),
        "low_pf_rows": ("low_pf_count", "sum"),
        "low_voltage_rows": ("low_voltage_count", "sum"),
        "risk_mean": ("diagnostic_risk_score", "mean"),
        relative_excess_display_col: (relative_excess_display_col, "sum"),
    }
    daily = (
        daily_source.groupby([MODULE_COL, "date"], observed=True)
        .agg(**aggregations)
        .reset_index()
    )
    daily["active_power_mean"] = daily["active_power_sum"] / daily["rows"]
    daily["pf_vi_weighted_pct"] = daily["pf_sum"] / daily["rows"]
    daily["low_pf_exposure_pct"] = daily["low_pf_rows"] / daily["rows"] * 100
    daily["low_voltage_exposure_pct"] = (
        daily["low_voltage_rows"] / daily["rows"] * 100
    )

    full_day_rows = int(24 * 60 * 60 / expected_interval_seconds)
    complete_daily = daily.loc[
        daily["rows"] >= full_day_rows * min_window_coverage
    ].copy()
    first_date = complete_daily["date"].min()
    last_date = complete_daily["date"].max()
    early = complete_daily.loc[
        complete_daily["date"] < first_date + pd.Timedelta(days=config.trend_days)
    ]
    late = complete_daily.loc[
        complete_daily["date"] > last_date - pd.Timedelta(days=config.trend_days)
    ]
    early_mean = early.groupby(MODULE_COL, observed=True)[
        list(COMPARISON_METRICS)
    ].mean().add_suffix("_early")
    late_mean = late.groupby(MODULE_COL, observed=True)[
        list(COMPARISON_METRICS)
    ].mean().add_suffix("_late")
    trend = early_mean.join(late_mean).reset_index()
    trend["active_power_change_pct"] = (
        trend["active_power_mean_late"] / trend["active_power_mean_early"] - 1
    ) * 100
    trend["pf_change_pp"] = (
        trend["pf_vi_weighted_pct_late"]
        - trend["pf_vi_weighted_pct_early"]
    )
    trend["low_pf_exposure_change_pp"] = (
        trend["low_pf_exposure_pct_late"]
        - trend["low_pf_exposure_pct_early"]
    )
    trend["low_voltage_exposure_change_pp"] = (
        trend["low_voltage_exposure_pct_late"]
        - trend["low_voltage_exposure_pct_early"]
    )
    fleet_daily = (
        complete_daily.groupby("date", observed=True)
        .agg(
            active_power_median=("active_power_mean", "median"),
            active_power_q25=("active_power_mean", lambda values: values.quantile(0.25)),
            active_power_q75=("active_power_mean", lambda values: values.quantile(0.75)),
            pf_median=("pf_vi_weighted_pct", "median"),
            pf_q25=("pf_vi_weighted_pct", lambda values: values.quantile(0.25)),
            pf_q75=("pf_vi_weighted_pct", lambda values: values.quantile(0.75)),
        )
        .reset_index()
    )
    return daily, complete_daily, trend, fleet_daily


def build_result_markdown(
    *,
    metadata: Mapping[str, Any],
    windows: pd.DataFrame,
    module_summary: pd.DataFrame,
    energy_summary: pd.DataFrame,
    anomaly_runs: pd.DataFrame,
    anomaly_cache_info: Mapping[str, Any],
    top_risk_windows: pd.DataFrame,
    trend_comparison: pd.DataFrame,
    unit_config: UnitConfig,
) -> str:
    """Build the Notebook narrative, with stable fallbacks for empty results."""

    if anomaly_cache_info["matched_rows"] == 0:
        anomaly_exposure_line = (
            "- 현재 설정 임계값을 넘은 저역률·저전압 원시행은 **0건**이다. "
            "이 결과는 임계값 범위의 관측 사실이며 이상 없음의 보증은 아니다."
        )
        anomaly_run_line = "- 원시 이상행이 없어 연속 이상 사건도 생성되지 않았다."
        anomaly_conclusion = (
            "설정 임계값 기준의 반복 저역률·저전압 근거는 없었다. "
            "다른 계측식 불일치와 현장 단위·사양 미확정 문제는 별도로 남는다."
        )
    else:
        top_modules = module_summary.loc[
            module_summary["diagnostic_exposure_pct"] > 0, MODULE_COL
        ].head(3).tolist()
        top_module_text = ", ".join(top_modules)
        anomaly_exposure_line = (
            f"- 이상 노출 상위 설비는 **{top_module_text}**다. "
            "저역률과 저전압은 원시 5초 데이터에서 분리 집계했다."
        )
        if anomaly_cache_info["truncated"]:
            anomaly_run_line = (
                "- 원시 이상행 캐시가 상한에서 잘렸으므로 run 길이 해석은 "
                "보존된 source-order head 범위로 제한한다."
            )
        elif anomaly_runs.empty:
            anomaly_run_line = "- 보존된 이상행에서 연속 사건을 구성할 수 없었다."
        else:
            max_raw_run = int(anomaly_runs["duration_seconds"].max())
            anomaly_run_line = (
                f"- 원시 이상치의 최장 연속 길이는 **{max_raw_run}초**다. "
                "장시간 연속 사건보다 짧고 산발적인 값이 우세하다."
            )
        anomaly_conclusion = (
            "설비별로 반복되는 저역률·저전압 값과 계측식 불일치가 확인된다. "
            "특히 저역률 시점에도 P/Q 계산 역률과 유효전력이 거의 변하지 않으므로 "
            "실제 손실보다 센서 또는 합성 데이터 이상 가능성을 먼저 검증해야 한다."
        )

    if trend_comparison.empty:
        trend_line = (
            "- 완전일 기준을 만족하는 초기·후기 구간이 없어 30일 변화량을 "
            "계산하지 않았다."
        )
    else:
        pf_valid = trend_comparison["pf_change_pp"].dropna()
        power_valid = trend_comparison["active_power_change_pct"].dropna()
        if pf_valid.empty or power_valid.empty:
            trend_line = "- 초기·후기 비교값이 유한하지 않아 30일 변화량을 요약하지 않았다."
        else:
            max_pf_change = trend_comparison.loc[pf_valid.abs().idxmax()]
            max_power_change = trend_comparison.loc[power_valid.abs().idxmax()]
            trend_line = (
                "- 첫 30일 대비 마지막 30일의 가장 큰 절대 역률 변화는 "
                f"**{max_pf_change['pf_change_pp']:.4f}%p** "
                f"({max_pf_change[MODULE_COL]}), 유효전력 변화는 "
                f"**{max_power_change['active_power_change_pct']:.3f}%** "
                f"({max_power_change[MODULE_COL]})다."
            )

    if unit_config.meter_integral_comparison_enabled:
        energy_error_abs_max = energy_summary["relative_error_pct"].abs().max()
        energy_comparison_line = (
            "- 확인된 단위로 변환한 누적 계수기와 5초 유효전력 적분의 "
            f"설비별 최대 절대 오차는 **{energy_error_abs_max:.4f}%**다."
        )
    else:
        energy_comparison_line = (
            "- `activePower`와 `accumActiveEnergy`의 현장 단위가 확인되지 않아 "
            "Wh/kWh 변환과 누적 계수기-적분 수치 비교를 수행하지 않았다."
        )

    if top_risk_windows.empty:
        worst_line = "- 유효 15분 구간이 없어 최고 진단 위험 구간을 선정하지 않았다."
    else:
        worst_window = top_risk_windows.iloc[0]
        worst_line = (
            "- 최고 진단 위험 15분 구간은 "
            f"**{worst_window[MODULE_COL]} / "
            f"{worst_window['window_start']:%Y-%m-%d %H:%M}**, 점수 "
            f"**{worst_window['diagnostic_risk_score']:.3f}**다."
        )

    local_start = windows["window_start"].min()
    local_end = windows["window_start"].max()
    local_range = (
        f"{local_start:%Y-%m-%d} ~ {local_end:%Y-%m-%d}"
        if pd.notna(local_start) and pd.notna(local_end)
        else "계산 불가"
    )
    return f'''
## 실행 결과 요약

- 원본은 **{metadata['rows']:,}행**, **{len(metadata['module_counts'])}개 설비**, 로컬 시간 **{local_range}** 범위다.
- 결측은 **{sum(metadata['missing_counts'].values()):,}건**, `operation`은 **{metadata['operation_counts']}**로 단일 상태다.
- `timestamp`는 **{metadata['quality_counts'].get('timestamp_non_increasing_steps', 0)}회** 역행하며, 약 **{metadata['timestamp_duplicate_key_excess_estimate']:,}개**의 중복 초과 키를 만든다. 분석에는 `localtime`을 사용했다.
{anomaly_exposure_line}
{anomaly_run_line}
{trend_line}
{energy_comparison_line}
{worst_line}

**판정:** 기간 중 특정 시점부터 계속 악화되는 효율 저하 근거는 약하다. {anomaly_conclusion}
'''


def analyze_scan_result(
    scan_result: ScanResult,
    unit_config: UnitConfig,
    config: AnalysisConfig = DEFAULT_ANALYSIS_CONFIG,
) -> EfficiencyAnalysisResult:
    """Compute all non-plotting detailed-analysis results from a scan result."""

    if not isinstance(unit_config, UnitConfig):
        raise TypeError("unit_config must be a UnitConfig")
    contract = _validate_scan_contract(scan_result, config)
    metadata = scan_result.metadata
    anomaly_cache_info = metadata["row_anomaly_cache"]

    (
        module_coverage,
        missing_table,
        quality_table,
        time_summary,
    ) = build_inventory_tables(scan_result)
    sample_profile = build_sample_profile(scan_result.sample, config)
    consistency_summary = build_meter_consistency_summary(scan_result.sample)
    (
        module_summary,
        energy_summary,
        energy_display_columns,
    ) = build_module_diagnostic_summary(
        scan_result.windows,
        metadata,
        unit_config,
    )
    anomaly_runs, run_summary = build_anomaly_run_tables(
        scan_result.anomalies,
        anomaly_cache_info,
        expected_interval_seconds=contract.expected_interval_seconds,
    )
    monthly = build_monthly_anomaly_exposure(scan_result.windows)
    (
        scored,
        top_risk_windows,
        top_excess_windows,
        risk_p95,
        risk_p99,
        expected_power_display_col,
        relative_excess_power_display_col,
        relative_excess_display_col,
        top_risk_columns,
    ) = score_valid_windows(scan_result.valid_windows, unit_config, config)
    top_risk_export = top_risk_windows.loc[:, list(top_risk_columns)]
    persistent_episodes = build_persistent_episodes(
        scored,
        window_minutes=contract.window_minutes,
        relative_excess_display_col=relative_excess_display_col,
        config=config,
    )
    daily, complete_daily, trend, fleet_daily = build_daily_trends(
        scored,
        expected_interval_seconds=contract.expected_interval_seconds,
        min_window_coverage=contract.min_window_coverage,
        relative_excess_display_col=relative_excess_display_col,
        config=config,
    )
    result_markdown = build_result_markdown(
        metadata=metadata,
        windows=scan_result.windows,
        module_summary=module_summary,
        energy_summary=energy_summary,
        anomaly_runs=anomaly_runs,
        anomaly_cache_info=anomaly_cache_info,
        top_risk_windows=top_risk_windows,
        trend_comparison=trend,
        unit_config=unit_config,
    )
    return EfficiencyAnalysisResult(
        config=config,
        unit_config=unit_config,
        scan_contract=contract,
        scan_fingerprint=str(metadata["cache_fingerprint"]),
        scan_cache_artifacts=MappingProxyType(
            {
                key: MappingProxyType(dict(value))
                for key, value in metadata["cache_artifacts"].items()
            }
        ),
        scan_provenance=MappingProxyType(dict(metadata["provenance"])),
        module_coverage=module_coverage,
        missing_table=missing_table,
        quality_table=quality_table,
        time_summary=time_summary,
        sample_profile=sample_profile,
        meter_consistency_summary=consistency_summary,
        energy_summary=energy_summary,
        module_diagnostic_summary=module_summary,
        anomaly_runs=anomaly_runs,
        anomaly_run_summary=run_summary,
        monthly_anomaly_exposure=monthly,
        scored_windows=scored,
        top_risk_windows=top_risk_windows,
        top_risk_export=top_risk_export,
        top_relative_excess_windows=top_excess_windows,
        persistent_episodes=persistent_episodes,
        daily_equipment_metrics=daily,
        complete_daily_metrics=complete_daily,
        early_vs_late_30day=trend,
        fleet_daily=fleet_daily,
        risk_p95=risk_p95,
        risk_p99=risk_p99,
        expected_power_display_col=expected_power_display_col,
        relative_excess_power_display_col=relative_excess_power_display_col,
        relative_excess_display_col=relative_excess_display_col,
        energy_display_columns=energy_display_columns,
        top_risk_columns=top_risk_columns,
        result_markdown=result_markdown,
    )


def _csv_artifact_record(path: Path) -> dict[str, Any]:
    digest = hashlib.sha256()
    size_bytes = 0
    line_count = 0
    last_byte = b""
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(8 * 1024 * 1024), b""):
            digest.update(chunk)
            size_bytes += len(chunk)
            line_count += chunk.count(b"\n")
            last_byte = chunk[-1:]
    if size_bytes and last_byte != b"\n":
        line_count += 1
    return {
        "path": path.name,
        "rows": max(line_count - 1, 0),
        "bytes": size_bytes,
        "sha256": digest.hexdigest(),
    }


def validate_analysis(
    scan_result: ScanResult,
    result: EfficiencyAnalysisResult,
    unit_config: UnitConfig,
) -> None:
    """Raise when scan, derived tables, units, or committed cache disagree."""

    if not isinstance(result, EfficiencyAnalysisResult):
        raise TypeError("result must be an EfficiencyAnalysisResult")
    if unit_config != result.unit_config:
        raise ValueError("unit_config does not match the analyzed result")
    contract = _validate_scan_contract(scan_result, result.config)
    metadata = scan_result.metadata
    anomaly_info = metadata["row_anomaly_cache"]
    if result.scan_contract != contract:
        raise AssertionError("result scan contract changed")
    if result.scan_fingerprint != metadata["cache_fingerprint"]:
        raise AssertionError("result scan fingerprint differs")
    if metadata["rows"] != sum(metadata["module_counts"].values()):
        raise AssertionError("module row counts do not sum to total rows")
    if len(metadata["module_counts"]) != scan_result.windows[MODULE_COL].nunique():
        raise AssertionError("module count differs from window table")
    if not scan_result.valid_windows["window_start"].notna().all():
        raise AssertionError("valid windows contain invalid local dates")
    if not np.isfinite(result.scored_windows["diagnostic_risk_score"]).all():
        raise AssertionError("diagnostic risk contains non-finite values")
    if not (result.scored_windows[result.relative_excess_display_col] >= 0).all():
        raise AssertionError("relative excess contains negative values")
    if scan_result.anomalies.columns[: len(ANOMALY_COLUMNS)].tolist() != ANOMALY_COLUMNS:
        raise AssertionError("anomaly schema differs from canonical columns")
    if metadata["row_anomaly_rows"] != anomaly_info["matched_rows"]:
        raise AssertionError("matched anomaly count differs")
    if len(scan_result.anomalies) != anomaly_info["cached_rows"]:
        raise AssertionError("cached anomaly count differs")
    if anomaly_info["matched_rows"] != (
        anomaly_info["cached_rows"] + anomaly_info["dropped_rows"]
    ):
        raise AssertionError("anomaly matched/cached/dropped counts disagree")
    if anomaly_info["cached_rows"] > anomaly_info["max_rows"]:
        raise AssertionError("anomaly cache exceeds its cap")
    if anomaly_info["peak_buffer_rows"] > anomaly_info["max_rows"]:
        raise AssertionError("anomaly peak buffer exceeds its cap")
    if anomaly_info["truncated"] != (anomaly_info["dropped_rows"] > 0):
        raise AssertionError("anomaly truncation flag disagrees with dropped rows")

    for key, expected in metadata["cache_artifacts"].items():
        path = Path(scan_result.artifact_paths[key])
        actual = _csv_artifact_record(path)
        if actual != expected:
            raise AssertionError(f"scan cache artifact differs: {key}")
    integration = metadata["power_integration"]
    if integration["valid_intervals"] + integration["excluded_intervals"] != (
        metadata["rows"] - len(metadata["module_counts"])
    ):
        raise AssertionError("N-1 integration interval accounting differs")
    if sum(
        values["integrated_interval_count"]
        for values in metadata["module_energy"].values()
    ) != integration["valid_intervals"]:
        raise AssertionError("module integration counts differ from total")
    if unit_config.meter_integral_comparison_enabled:
        assert_meter_integral_consistency(
            result.module_diagnostic_summary["relative_error_pct"],
            config=unit_config,
            max_abs_error_pct=result.config.meter_max_abs_error_pct,
        )
    if not result.anomaly_runs.empty and not (
        result.anomaly_runs["start"] <= result.anomaly_runs["end"]
    ).all():
        raise AssertionError("anomaly run starts after its end")
    if tuple(result.export_tables()) != tuple(
        filename for filename, _ in EXPORT_TABLE_FIELDS
    ):
        raise AssertionError("analysis export table order differs")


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
        frame.to_csv(temporary, index=False)
        with temporary.open("rb") as stream:
            os.fsync(stream.fileno())
        os.replace(temporary, destination)
        _fsync_directory(destination.parent)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise
    return _csv_artifact_record(destination)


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
        json.dump(payload, handle, ensure_ascii=False, indent=2, allow_nan=False)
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
def _analysis_output_lock(output_dir: Path) -> Iterator[None]:
    """Serialize downstream commits that share one output directory."""

    output_dir.mkdir(parents=True, exist_ok=True)
    lock_path = output_dir / ANALYSIS_LOCK_NAME
    with lock_path.open("a+b") as stream:
        fcntl.flock(stream.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(stream.fileno(), fcntl.LOCK_UN)


def export_analysis_tables(
    result: EfficiencyAnalysisResult,
    output_dir: str | Path,
) -> dict[str, dict[str, Any]]:
    """Commit the 11 canonical CSVs under a lock, then metadata last."""

    if not isinstance(result, EfficiencyAnalysisResult):
        raise TypeError("result must be an EfficiencyAnalysisResult")
    destination = Path(output_dir)
    with _analysis_output_lock(destination):
        metadata_path = destination / ANALYSIS_METADATA_NAME
        metadata_path.unlink(missing_ok=True)
        _fsync_directory(destination)

        records: dict[str, dict[str, Any]] = {}
        for filename, frame in result.export_tables().items():
            records[filename] = _atomic_write_csv(frame, destination / filename)

        metadata = {
            "schema_version": ANALYSIS_SCHEMA_VERSION,
            "analysis_code_version": ANALYSIS_CODE_VERSION,
            "generated_at_utc": datetime.now(timezone.utc)
            .isoformat(timespec="seconds")
            .replace("+00:00", "Z"),
            "git": collect_git_state(Path(__file__).resolve().parent),
            "runtime": collect_runtime_versions(
                {"numpy": "numpy", "pandas": "pandas"}
            ),
            "source": dict(result.scan_provenance["source"]),
            "scan_provenance": dict(result.scan_provenance),
            "scan_cache_fingerprint": result.scan_fingerprint,
            "scan_cache_artifacts": {
                key: dict(value)
                for key, value in result.scan_cache_artifacts.items()
            },
            "generator": {
                "path": Path(__file__).name,
                "sha256": sha256_file(__file__),
            },
            "analysis_config": result.config.to_dict(),
            "unit_config": asdict(result.unit_config),
            "artifacts": records,
        }
        _atomic_write_json(metadata, metadata_path)
        return records


def _cli_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Load or build the detailed RTU scan cache, run the shared "
            "post-scan analysis, and atomically export its tables."
        )
    )
    parser.add_argument("--data-path", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--force-rescan", action="store_true")
    return parser


def cli(argv: Sequence[str] | None = None) -> int:
    """Run the canonical native-unit analysis and print one safe JSON summary."""

    args = _cli_parser().parse_args(None if argv is None else list(argv))
    paths = ScanPaths(data_path=args.data_path, output_dir=args.output_dir)
    scan_result = load_or_scan(
        paths,
        config=DEFAULT_SCAN_CONFIG,
        force_rescan=args.force_rescan,
        progress=lambda message: print(message, file=sys.stderr),
    )
    unit_config = UnitConfig()
    result = analyze_scan_result(
        scan_result,
        unit_config,
        config=DEFAULT_ANALYSIS_CONFIG,
    )
    validate_analysis(scan_result, result, unit_config)
    artifact_records = export_analysis_tables(result, paths.output_dir)
    summary = {
        "analysis_code_version": ANALYSIS_CODE_VERSION,
        "analysis_schema_version": ANALYSIS_SCHEMA_VERSION,
        "analysis_table_rows": int(
            sum(record["rows"] for record in artifact_records.values())
        ),
        "analysis_tables": int(len(artifact_records)),
        "data_source": scan_result.data_source,
        "rows": int(scan_result.metadata["rows"]),
        "scan_cache_fingerprint": result.scan_fingerprint,
        "valid_windows": int(len(scan_result.valid_windows)),
        "windows": int(len(scan_result.windows)),
    }
    print(json.dumps(summary, ensure_ascii=False, sort_keys=True, allow_nan=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(cli())
