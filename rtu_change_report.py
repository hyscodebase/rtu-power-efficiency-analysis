"""Deterministic, local-only monthly relative-change screening reports."""

from __future__ import annotations

import argparse
import calendar
import fcntl
import hashlib
import json
import math
import os
import subprocess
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
import rtu_provenance
from rtu_provenance import build_provenance, sha256_file


CHANGE_REPORT_SCHEMA_VERSION = 1
CHANGE_REPORT_CODE_VERSION = "rtu-change-report-v1"
CHANGE_REPORT_METADATA_NAME = "change_report_metadata.json"
CHANGE_REPORT_LOCK_NAME = ".change_report.lock"
CHANGE_REPORT_NAME = "MONTHLY_CHANGE_REPORT.md"
CHANGE_REPORT_CODE_PATHS = (
    Path(__file__),
    Path(rtu_efficiency_analysis.__file__),
    Path(rtu_provenance.__file__),
)

DAILY_INPUT_NAME = "daily_equipment_metrics.csv"
MONTHLY_INPUT_NAME = "monthly_anomaly_exposure.csv"
ANALYSIS_METADATA_NAME = "analysis_metadata.json"
MODULE_COL = "module(equipment)"

METRIC_ORDER = (
    "active_power_mean_native",
    "pf_vi_weighted_pct",
    "risk_mean",
    "low_pf_exposure_pct",
    "low_voltage_exposure_pct",
)

MONTHLY_DIAGNOSTIC_COLUMNS = (
    "equipment_alias",
    "month",
    "observed_days",
    "calendar_days",
    "date_coverage_ratio",
    "daily_valid_coverage_ratio",
    "monthly_all_coverage_ratio",
    "coverage_ratio",
    "month_complete",
    "eligible",
    "daily_valid_rows",
    "monthly_all_rows",
    "trailing_scope_rows",
    "active_power_mean_native",
    "pf_vi_weighted_pct",
    "risk_mean",
    "low_pf_exposure_pct",
    "low_voltage_exposure_pct",
    "low_pf_rows",
    "low_voltage_rows",
    "active_power_daily_median",
    "active_power_daily_mad",
    "pf_daily_median",
    "pf_daily_mad",
    "risk_daily_median",
    "risk_daily_mad",
    "low_pf_daily_median",
    "low_pf_daily_mad",
    "low_voltage_daily_median",
    "low_voltage_daily_mad",
)

RELATIVE_CHANGE_COLUMNS = (
    "equipment_alias",
    "reference_month",
    "target_month",
    "metric",
    "change_kind",
    "metric_role",
    "robust_shift_basis",
    "reference_value",
    "target_value",
    "change_defined",
    "change_value",
    "direction",
    "robust_shift",
    "practical_threshold",
    "magnitude_exceeded",
    "comparison_eligible",
    "provisional",
    "screen_level",
    "fleet_median_change",
    "fleet_same_direction_fraction",
)

LATEST_REVIEW_COLUMNS = (
    "equipment_alias",
    "reference_month",
    "target_month",
    "provisional",
    "target_coverage_ratio",
    "screen_level",
    "priority_metric_count",
    "review_metric_count",
    "flagged_metrics",
)

EXPORT_TABLES = (
    ("monthly_equipment_diagnostics.csv", "monthly_equipment_diagnostics"),
    ("monthly_relative_changes.csv", "monthly_relative_changes"),
    ("latest_equipment_review.csv", "latest_equipment_review"),
)

DAILY_COLUMNS = (
    MODULE_COL,
    "date",
    "rows",
    "active_power_sum",
    "pf_sum",
    "low_pf_rows",
    "low_voltage_rows",
    "risk_mean",
    "relative_excess_active_power_time_native_hours",
    "active_power_mean",
    "pf_vi_weighted_pct",
    "low_pf_exposure_pct",
    "low_voltage_exposure_pct",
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

INTERPRETATION_CAVEAT = (
    "This label-free report is descriptive screening only. It does not estimate "
    "accuracy, false-positive rate, fault probability, energy efficiency, "
    "standards compliance, statistical significance, causality, or operational "
    "impact. Units remain unconfirmed/native. Weather, season, schedule, load, "
    "coverage, and autocorrelation may explain changes. Analyst-chosen thresholds "
    "are not validated decision limits. Equipment IDs are output-local pseudonyms, "
    "not anonymous or linkage-safe; companion tracked summaries permit re-linkage, "
    "so real numeric report artifacts are local-only and not approved for public "
    "release or deployment."
)


@dataclass(frozen=True)
class ChangeReportConfig:
    min_observed_days: int = 14
    min_coverage_ratio: float = 0.80
    reference_zero_epsilon: float = 1e-12
    review_robust_shift: float = 2.0
    priority_robust_shift: float = 3.0
    priority_magnitude_factor: float = 2.0
    practical_thresholds: tuple[tuple[str, float], ...] = (
        ("active_power_mean_native", 10.0),
        ("pf_vi_weighted_pct", 1.0),
        ("risk_mean", 10.0),
        ("low_pf_exposure_pct", 2.0),
        ("low_voltage_exposure_pct", 2.0),
    )
    robust_scale_floors: tuple[tuple[str, float], ...] = (
        ("active_power_mean_native", 1e-6),
        ("pf_vi_weighted_pct", 0.1),
        ("risk_mean", 1e-6),
        ("low_pf_exposure_pct", 0.1),
        ("low_voltage_exposure_pct", 0.1),
    )

    def __post_init__(self) -> None:
        if (
            isinstance(self.min_observed_days, bool)
            or not isinstance(self.min_observed_days, int)
            or self.min_observed_days <= 0
            or self.min_observed_days > 31
        ):
            raise ValueError("min_observed_days must be an integer from 1 to 31")
        finite_positive = (
            self.min_coverage_ratio,
            self.reference_zero_epsilon,
            self.review_robust_shift,
            self.priority_robust_shift,
            self.priority_magnitude_factor,
        )
        if any(not math.isfinite(float(value)) or float(value) <= 0 for value in finite_positive):
            raise ValueError("change-report numeric thresholds must be finite and positive")
        if self.min_coverage_ratio > 1:
            raise ValueError("min_coverage_ratio cannot exceed one")
        if self.priority_robust_shift < self.review_robust_shift:
            raise ValueError("priority robust shift cannot be below review")
        if self.priority_magnitude_factor < 1:
            raise ValueError("priority magnitude factor cannot be below one")
        for label, values in (
            ("practical_thresholds", self.practical_thresholds),
            ("robust_scale_floors", self.robust_scale_floors),
        ):
            names = tuple(name for name, _ in values)
            if names != METRIC_ORDER:
                raise ValueError(f"{label} must use the canonical metric order")
            if any(not math.isfinite(float(value)) or float(value) <= 0 for _, value in values):
                raise ValueError(f"{label} values must be finite and positive")

    def to_dict(self) -> dict[str, Any]:
        payload = asdict(self)
        payload["practical_thresholds"] = {
            name: float(value) for name, value in self.practical_thresholds
        }
        payload["robust_scale_floors"] = {
            name: float(value) for name, value in self.robust_scale_floors
        }
        return payload


DEFAULT_CHANGE_REPORT_CONFIG = ChangeReportConfig()


@dataclass(frozen=True)
class ChangeReportPaths:
    analysis_metadata_path: Path
    daily_metrics_path: Path
    monthly_exposure_path: Path
    output_dir: Path

    def __post_init__(self) -> None:
        for field in (
            "analysis_metadata_path",
            "daily_metrics_path",
            "monthly_exposure_path",
            "output_dir",
        ):
            object.__setattr__(self, field, Path(getattr(self, field)))

    @property
    def metadata_path(self) -> Path:
        return self.output_dir / CHANGE_REPORT_METADATA_NAME


@dataclass(frozen=True)
class ChangeReportInput:
    daily: pd.DataFrame
    monthly: pd.DataFrame
    daily_artifact: Mapping[str, Any]
    monthly_artifact: Mapping[str, Any]
    analysis_metadata_artifact: Mapping[str, Any]
    analysis_code_version: str
    analysis_config: Mapping[str, Any]
    unit_config: Mapping[str, Any]
    raw_source: Mapping[str, Any]
    scan_cache_fingerprint: str


@dataclass(frozen=True)
class ChangeReportResult:
    config: ChangeReportConfig
    input_daily_rows: int
    input_monthly_rows: int
    equipment_alias_count: int
    analysis_code_version: str
    analysis_config: Mapping[str, Any]
    unit_config: Mapping[str, Any]
    raw_source: Mapping[str, Any]
    scan_cache_fingerprint: str
    daily_artifact: Mapping[str, Any]
    monthly_artifact: Mapping[str, Any]
    analysis_metadata_artifact: Mapping[str, Any]
    provenance: Mapping[str, Any]
    monthly_equipment_diagnostics: pd.DataFrame
    monthly_relative_changes: pd.DataFrame
    latest_equipment_review: pd.DataFrame
    report_markdown: str
    result_integrity_sha256: str

    def export_tables(self) -> dict[str, pd.DataFrame]:
        return {filename: getattr(self, field) for filename, field in EXPORT_TABLES}


def default_change_report_paths() -> ChangeReportPaths:
    analysis_dir = Path("rtu_efficiency_outputs")
    return ChangeReportPaths(
        analysis_metadata_path=analysis_dir / ANALYSIS_METADATA_NAME,
        daily_metrics_path=analysis_dir / DAILY_INPUT_NAME,
        monthly_exposure_path=analysis_dir / MONTHLY_INPUT_NAME,
        output_dir=Path("rtu_change_report_outputs"),
    )


def _canonical_json(payload: Mapping[str, Any]) -> bytes:
    return json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")


def _canonical_fingerprint(payload: Mapping[str, Any]) -> str:
    return hashlib.sha256(_canonical_json(payload)).hexdigest()


def _hash_artifact(path: Path, *, include_rows: bool = False) -> dict[str, Any]:
    digest = hashlib.sha256()
    size = 0
    lines = 0
    last = b""
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(8 * 1024 * 1024), b""):
            digest.update(chunk)
            size += len(chunk)
            if include_rows:
                lines += chunk.count(b"\n")
                last = chunk[-1:]
    record: dict[str, Any] = {"path": path.name, "bytes": size, "sha256": digest.hexdigest()}
    if include_rows:
        if size and last != b"\n":
            lines += 1
        record["rows"] = max(lines - 1, 0)
    return record


def _require_sha256(value: Any, label: str) -> str:
    if (
        not isinstance(value, str)
        or len(value) != 64
        or any(char not in "0123456789abcdef" for char in value)
    ):
        raise ValueError(f"{label} must be a lowercase SHA-256")
    return value


@contextmanager
def _analysis_source_lock(paths: ChangeReportPaths) -> Iterator[None]:
    lock_path = paths.analysis_metadata_path.parent / ".analysis.lock"
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with lock_path.open("a+b") as stream:
        fcntl.flock(stream.fileno(), fcntl.LOCK_SH)
        try:
            yield
        finally:
            fcntl.flock(stream.fileno(), fcntl.LOCK_UN)


@contextmanager
def _change_report_output_lock(output_dir: Path) -> Iterator[None]:
    output_dir.mkdir(parents=True, exist_ok=True)
    lock_path = output_dir / CHANGE_REPORT_LOCK_NAME
    with lock_path.open("a+b") as stream:
        fcntl.flock(stream.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(stream.fileno(), fcntl.LOCK_UN)


def _validate_input_frames(daily: pd.DataFrame, monthly: pd.DataFrame) -> None:
    if tuple(daily.columns) != DAILY_COLUMNS:
        raise ValueError("daily metrics schema differs from the canonical summary")
    if tuple(monthly.columns) != MONTHLY_COLUMNS:
        raise ValueError("monthly exposure schema differs from the canonical summary")
    if daily.empty or monthly.empty:
        raise ValueError("change-report inputs cannot be empty")
    if daily.duplicated([MODULE_COL, "date"]).any():
        raise ValueError("daily equipment/date keys must be unique")
    if monthly.duplicated([MODULE_COL, "month"]).any():
        raise ValueError("monthly equipment/month keys must be unique")
    if set(daily[MODULE_COL].astype(str)) != set(monthly[MODULE_COL].astype(str)):
        raise ValueError("daily and monthly equipment sets differ")

    daily_dates = pd.to_datetime(daily["date"], format="%Y-%m-%d", errors="coerce")
    monthly_periods = pd.to_datetime(monthly["month"], format="%Y-%m", errors="coerce")
    if daily_dates.isna().any() or monthly_periods.isna().any():
        raise ValueError("daily/monthly calendar keys are invalid")
    if (daily_dates.dt.strftime("%Y-%m-%d") != daily["date"].astype(str)).any():
        raise ValueError("daily dates are not canonical YYYY-MM-DD")
    if (monthly_periods.dt.strftime("%Y-%m") != monthly["month"].astype(str)).any():
        raise ValueError("monthly keys are not canonical YYYY-MM")

    daily_numeric = [column for column in DAILY_COLUMNS if column not in {MODULE_COL, "date"}]
    monthly_numeric = [column for column in MONTHLY_COLUMNS if column not in {MODULE_COL, "month"}]
    if not np.isfinite(daily[daily_numeric].to_numpy(dtype="float64")).all():
        raise ValueError("daily metrics contain non-finite values")
    if not np.isfinite(monthly[monthly_numeric].to_numpy(dtype="float64")).all():
        raise ValueError("monthly exposure contains non-finite values")
    for frame, total, count_columns in (
        (daily, "rows", ("low_pf_rows", "low_voltage_rows")),
        (monthly, "total_rows", ("low_pf_rows", "low_voltage_rows")),
    ):
        totals = frame[total].to_numpy(dtype="float64")
        if np.any(totals <= 0) or not np.equal(totals, np.rint(totals)).all():
            raise ValueError(f"{total} must contain positive integers")
        for column in count_columns:
            counts = frame[column].to_numpy(dtype="float64")
            if (
                np.any(counts < 0)
                or not np.equal(counts, np.rint(counts)).all()
                or np.any(counts > totals)
            ):
                raise ValueError(f"{column} is outside count bounds")

    daily_rows = daily["rows"].to_numpy(dtype="float64")
    checks = (
        (daily["active_power_mean"], daily["active_power_sum"] / daily_rows, "daily active-power mean"),
        (daily["pf_vi_weighted_pct"], daily["pf_sum"] / daily_rows, "daily PF mean"),
        (daily["low_pf_exposure_pct"], 100 * daily["low_pf_rows"] / daily_rows, "daily low-PF exposure"),
        (daily["low_voltage_exposure_pct"], 100 * daily["low_voltage_rows"] / daily_rows, "daily low-voltage exposure"),
    )
    monthly_rows = monthly["total_rows"].to_numpy(dtype="float64")
    monthly_checks = (
        (monthly["low_pf_exposure_pct"], 100 * monthly["low_pf_rows"] / monthly_rows, "monthly low-PF exposure"),
        (monthly["low_voltage_exposure_pct"], 100 * monthly["low_voltage_rows"] / monthly_rows, "monthly low-voltage exposure"),
    )
    for actual, expected, label in (*checks, *monthly_checks):
        if not np.allclose(
            np.asarray(actual, dtype="float64"),
            np.asarray(expected, dtype="float64"),
            rtol=1e-10,
            atol=1e-10,
        ):
            raise ValueError(f"{label} differs from counts/sums")


def _load_change_report_input_unlocked(
    paths: ChangeReportPaths,
    config: ChangeReportConfig,
) -> ChangeReportInput:
    if not isinstance(paths, ChangeReportPaths):
        raise TypeError("paths must be ChangeReportPaths")
    if not isinstance(config, ChangeReportConfig):
        raise TypeError("config must be ChangeReportConfig")
    metadata_record = _hash_artifact(paths.analysis_metadata_path)
    metadata = json.loads(paths.analysis_metadata_path.read_text(encoding="utf-8"))
    expected_generator = {
        "path": Path(rtu_efficiency_analysis.__file__).name,
        "sha256": sha256_file(rtu_efficiency_analysis.__file__),
    }
    if metadata.get("generator") != expected_generator:
        raise ValueError("analysis metadata generator differs from current code")
    if metadata.get("analysis_code_version") != rtu_efficiency_analysis.ANALYSIS_CODE_VERSION:
        raise ValueError("analysis metadata code version differs")
    unit_config = metadata.get("unit_config")
    if not isinstance(unit_config, dict) or unit_config.get("units_confirmed") is not False:
        raise ValueError("change-report v1 requires the unconfirmed/native unit contract")
    raw_source = metadata.get("source")
    if not isinstance(raw_source, dict) or set(raw_source) != {
        "file_name",
        "size_bytes",
        "sha256",
    }:
        raise ValueError("analysis raw-source provenance fields differ")
    source_name = raw_source.get("file_name")
    source_size = raw_source.get("size_bytes")
    if (
        not isinstance(source_name, str)
        or not source_name
        or Path(source_name).name != source_name
        or "/" in source_name
        or "\\" in source_name
    ):
        raise ValueError("analysis raw-source provenance must use a safe basename")
    if (
        isinstance(source_size, bool)
        or not isinstance(source_size, int)
        or source_size <= 0
    ):
        raise ValueError("analysis raw-source byte size is invalid")
    _require_sha256(raw_source.get("sha256"), "analysis raw-source SHA-256")
    artifacts = metadata.get("artifacts")
    if not isinstance(artifacts, dict):
        raise ValueError("analysis metadata artifact records are missing")
    daily_record = _hash_artifact(paths.daily_metrics_path, include_rows=True)
    monthly_record = _hash_artifact(paths.monthly_exposure_path, include_rows=True)
    if daily_record != artifacts.get(DAILY_INPUT_NAME):
        raise ValueError("daily metrics differ from analysis metadata")
    if monthly_record != artifacts.get(MONTHLY_INPUT_NAME):
        raise ValueError("monthly exposure differs from analysis metadata")

    daily = pd.read_csv(paths.daily_metrics_path)
    monthly = pd.read_csv(paths.monthly_exposure_path)
    _validate_input_frames(daily, monthly)
    fingerprint = _require_sha256(metadata.get("scan_cache_fingerprint"), "scan cache fingerprint")
    return ChangeReportInput(
        daily=daily,
        monthly=monthly,
        daily_artifact=MappingProxyType(daily_record),
        monthly_artifact=MappingProxyType(monthly_record),
        analysis_metadata_artifact=MappingProxyType(metadata_record),
        analysis_code_version=str(metadata.get("analysis_code_version")),
        analysis_config=MappingProxyType(dict(metadata.get("analysis_config", {}))),
        unit_config=MappingProxyType(dict(unit_config)),
        raw_source=MappingProxyType(dict(raw_source)),
        scan_cache_fingerprint=fingerprint,
    )


def load_change_report_input(
    paths: ChangeReportPaths,
    config: ChangeReportConfig = DEFAULT_CHANGE_REPORT_CONFIG,
) -> ChangeReportInput:
    """Load the two metadata-bound aggregate inputs under the analysis SH lock."""

    with _analysis_source_lock(paths):
        return _load_change_report_input_unlocked(paths, config)


def _median_mad(values: pd.Series) -> tuple[float, float]:
    array = values.to_numpy(dtype="float64")
    median = float(np.median(array))
    mad = float(np.median(np.abs(array - median)))
    return median, mad


def _months_are_consecutive(reference: str, target: str) -> bool:
    left = pd.Period(reference, freq="M")
    right = pd.Period(target, freq="M")
    return right.ordinal == left.ordinal + 1


def _metric_spec(metric: str) -> tuple[str, str, str, str, str]:
    specs = {
        "active_power_mean_native": (
            "percent",
            "context_only",
            "daily_valid_distribution",
            "active_power_daily_median",
            "active_power_daily_mad",
        ),
        "pf_vi_weighted_pct": (
            "percentage_point",
            "lower_is_review_direction",
            "daily_valid_distribution",
            "pf_daily_median",
            "pf_daily_mad",
        ),
        "risk_mean": (
            "percent",
            "higher_is_review_direction",
            "daily_valid_distribution",
            "risk_daily_median",
            "risk_daily_mad",
        ),
        "low_pf_exposure_pct": (
            "percentage_point",
            "higher_is_review_direction",
            "daily_valid_exposure_corroboration",
            "low_pf_daily_median",
            "low_pf_daily_mad",
        ),
        "low_voltage_exposure_pct": (
            "percentage_point",
            "higher_is_review_direction",
            "daily_valid_exposure_corroboration",
            "low_voltage_daily_median",
            "low_voltage_daily_mad",
        ),
    }
    if metric not in specs:
        raise ValueError(f"unknown change-report metric: {metric}")
    return specs[metric]


def _direction(value: float, *, defined: bool, epsilon: float) -> str:
    if not defined:
        return "undefined"
    if value > epsilon:
        return "increase"
    if value < -epsilon:
        return "decrease"
    return "unchanged"


def _magnitude_exceeded(metric_role: str, value: float, threshold: float) -> bool:
    if metric_role == "context_only":
        return abs(value) >= threshold
    if metric_role == "lower_is_review_direction":
        return value <= -threshold
    return value >= threshold


def _build_monthly_diagnostics(
    change_input: ChangeReportInput,
    config: ChangeReportConfig,
) -> pd.DataFrame:
    daily = change_input.daily.copy()
    monthly = change_input.monthly.copy()
    daily["_date"] = pd.to_datetime(daily["date"], format="%Y-%m-%d")
    daily["_month"] = daily["_date"].dt.strftime("%Y-%m")
    modules = sorted(daily[MODULE_COL].astype(str).unique())
    aliases = {module: f"EQ-{index:02d}" for index, module in enumerate(modules, 1)}
    monthly_lookup = monthly.set_index([MODULE_COL, "month"])
    if not monthly_lookup.index.is_unique:
        raise ValueError("monthly equipment/month keys must be unique")
    scan_contract = dict(change_input.analysis_config).get("scan_contract")
    if not isinstance(scan_contract, dict):
        raise ValueError("analysis scan contract is missing")
    interval_seconds = scan_contract.get("expected_interval_seconds")
    if (
        isinstance(interval_seconds, bool)
        or not isinstance(interval_seconds, (int, float))
        or not math.isfinite(float(interval_seconds))
        or float(interval_seconds) <= 0
        or not math.isclose(86400 / float(interval_seconds), round(86400 / float(interval_seconds)))
    ):
        raise ValueError("expected interval must divide one day into whole rows")
    expected_rows_per_day = int(round(86400 / float(interval_seconds)))

    rows: list[dict[str, Any]] = []
    for (module, month), group in daily.groupby(
        [MODULE_COL, "_month"], observed=True, sort=True
    ):
        key = (module, month)
        if key not in monthly_lookup.index:
            raise ValueError("daily month is absent from monthly exposure")
        monthly_row = monthly_lookup.loc[key]
        daily_rows = int(group["rows"].sum())
        monthly_rows = int(monthly_row["total_rows"])
        if monthly_rows < daily_rows:
            raise ValueError("monthly all-window rows cannot be below daily valid rows")
        observed_days = int(group["_date"].dt.date.nunique())
        parsed_month = pd.Period(str(month), freq="M")
        calendar_days = calendar.monthrange(parsed_month.year, parsed_month.month)[1]
        expected_month_rows = calendar_days * expected_rows_per_day
        date_coverage = min(observed_days / calendar_days, 1.0)
        daily_coverage = min(daily_rows / expected_month_rows, 1.0)
        monthly_coverage = min(monthly_rows / expected_month_rows, 1.0)
        coverage = min(date_coverage, daily_coverage, monthly_coverage)
        month_complete = bool(
            observed_days == calendar_days
            and daily_rows >= expected_month_rows
            and monthly_rows >= expected_month_rows
        )
        eligible = (
            observed_days >= config.min_observed_days
            and coverage >= config.min_coverage_ratio
        )

        active_median, active_mad = _median_mad(group["active_power_mean"])
        pf_median, pf_mad = _median_mad(group["pf_vi_weighted_pct"])
        risk_median, risk_mad = _median_mad(group["risk_mean"])
        low_pf_median, low_pf_mad = _median_mad(group["low_pf_exposure_pct"])
        low_voltage_median, low_voltage_mad = _median_mad(
            group["low_voltage_exposure_pct"]
        )
        rows.append(
            {
                "equipment_alias": aliases[str(module)],
                "month": str(month),
                "observed_days": observed_days,
                "calendar_days": calendar_days,
                "date_coverage_ratio": float(date_coverage),
                "daily_valid_coverage_ratio": float(daily_coverage),
                "monthly_all_coverage_ratio": float(monthly_coverage),
                "coverage_ratio": float(coverage),
                "month_complete": bool(month_complete),
                "eligible": bool(eligible),
                "daily_valid_rows": daily_rows,
                "monthly_all_rows": monthly_rows,
                "trailing_scope_rows": monthly_rows - daily_rows,
                "active_power_mean_native": float(
                    group["active_power_sum"].sum() / daily_rows
                ),
                "pf_vi_weighted_pct": float(group["pf_sum"].sum() / daily_rows),
                "risk_mean": float(
                    np.average(
                        group["risk_mean"].to_numpy(dtype="float64"),
                        weights=group["rows"].to_numpy(dtype="float64"),
                    )
                ),
                "low_pf_exposure_pct": float(monthly_row["low_pf_exposure_pct"]),
                "low_voltage_exposure_pct": float(
                    monthly_row["low_voltage_exposure_pct"]
                ),
                "low_pf_rows": int(monthly_row["low_pf_rows"]),
                "low_voltage_rows": int(monthly_row["low_voltage_rows"]),
                "active_power_daily_median": active_median,
                "active_power_daily_mad": active_mad,
                "pf_daily_median": pf_median,
                "pf_daily_mad": pf_mad,
                "risk_daily_median": risk_median,
                "risk_daily_mad": risk_mad,
                "low_pf_daily_median": low_pf_median,
                "low_pf_daily_mad": low_pf_mad,
                "low_voltage_daily_median": low_voltage_median,
                "low_voltage_daily_mad": low_voltage_mad,
            }
        )

    expected_monthly_keys = {
        (aliases[str(module)], str(month))
        for module, month in monthly[[MODULE_COL, "month"]].itertuples(index=False, name=None)
    }
    actual_keys = {(row["equipment_alias"], row["month"]) for row in rows}
    if actual_keys != expected_monthly_keys:
        raise ValueError("daily and monthly equipment/month coverage differs")
    result = pd.DataFrame(rows).loc[:, list(MONTHLY_DIAGNOSTIC_COLUMNS)]
    return result.sort_values(["equipment_alias", "month"], kind="stable").reset_index(
        drop=True
    )


def _build_relative_changes(
    monthly: pd.DataFrame,
    config: ChangeReportConfig,
) -> pd.DataFrame:
    thresholds = dict(config.practical_thresholds)
    floors = dict(config.robust_scale_floors)
    latest_month = str(monthly["month"].max())
    rows: list[dict[str, Any]] = []
    for alias, group in monthly.groupby("equipment_alias", observed=True, sort=True):
        ordered = group.sort_values("month", kind="stable").reset_index(drop=True)
        for index in range(1, len(ordered)):
            reference = ordered.iloc[index - 1]
            target = ordered.iloc[index]
            reference_month = str(reference["month"])
            target_month = str(target["month"])
            if not _months_are_consecutive(reference_month, target_month):
                raise ValueError("monthly comparisons must be consecutive")
            comparison_eligible = bool(reference["eligible"] and target["eligible"])
            provisional = bool(
                target_month == latest_month and not bool(target["month_complete"])
            )
            for metric in METRIC_ORDER:
                kind, role, robust_basis, median_column, mad_column = _metric_spec(metric)
                reference_value = float(reference[metric])
                target_value = float(target[metric])
                if kind == "percent":
                    defined = abs(reference_value) > config.reference_zero_epsilon
                    change = (
                        100.0 * (target_value - reference_value) / abs(reference_value)
                        if defined
                        else 0.0
                    )
                else:
                    defined = True
                    change = target_value - reference_value
                scale = max(
                    1.4826 * float(reference[mad_column]),
                    float(floors[metric]),
                )
                robust_shift = abs(
                    float(target[median_column]) - float(reference[median_column])
                ) / scale
                threshold = float(thresholds[metric])
                magnitude = bool(
                    defined and _magnitude_exceeded(role, change, threshold)
                )
                priority_magnitude = bool(
                    defined
                    and _magnitude_exceeded(
                        role, change, threshold * config.priority_magnitude_factor
                    )
                )
                if not comparison_eligible:
                    level = "ineligible"
                elif priority_magnitude and robust_shift >= config.priority_robust_shift:
                    level = "priority"
                elif magnitude and robust_shift >= config.review_robust_shift:
                    level = "review"
                else:
                    level = "none"
                rows.append(
                    {
                        "equipment_alias": str(alias),
                        "reference_month": reference_month,
                        "target_month": target_month,
                        "metric": metric,
                        "change_kind": kind,
                        "metric_role": role,
                        "robust_shift_basis": robust_basis,
                        "reference_value": reference_value,
                        "target_value": target_value,
                        "change_defined": bool(defined),
                        "change_value": float(change),
                        "direction": _direction(
                            change,
                            defined=defined,
                            epsilon=config.reference_zero_epsilon,
                        ),
                        "robust_shift": float(robust_shift),
                        "practical_threshold": threshold,
                        "magnitude_exceeded": magnitude,
                        "comparison_eligible": comparison_eligible,
                        "provisional": provisional,
                        "screen_level": level,
                        "fleet_median_change": 0.0,
                        "fleet_same_direction_fraction": 0.0,
                    }
                )

    changes = pd.DataFrame(rows).loc[:, list(RELATIVE_CHANGE_COLUMNS)]
    metric_order = {metric: index for index, metric in enumerate(METRIC_ORDER)}
    changes["_metric_order"] = changes["metric"].map(metric_order)
    changes = changes.sort_values(
        ["equipment_alias", "reference_month", "target_month", "_metric_order"],
        kind="stable",
    ).drop(columns="_metric_order").reset_index(drop=True)
    for _, indices in changes.groupby(
        ["reference_month", "target_month", "metric"], observed=True, sort=False
    ).groups.items():
        group = changes.loc[indices]
        valid = group["comparison_eligible"] & group["change_defined"]
        valid_values = group.loc[valid, "change_value"].to_numpy(dtype="float64")
        median = float(np.median(valid_values)) if len(valid_values) else 0.0
        changes.loc[indices, "fleet_median_change"] = median
        for row_index in indices:
            row = changes.loc[row_index]
            if not bool(row["comparison_eligible"] and row["change_defined"]):
                fraction = 0.0
            else:
                sign = int(np.sign(float(row["change_value"])))
                signs = np.sign(valid_values).astype("int64")
                fraction = float(np.mean(signs == sign)) if len(signs) else 0.0
            changes.at[row_index, "fleet_same_direction_fraction"] = fraction
    return changes.loc[:, list(RELATIVE_CHANGE_COLUMNS)]


def _build_latest_review(
    monthly: pd.DataFrame,
    changes: pd.DataFrame,
) -> pd.DataFrame:
    latest_target = str(changes["target_month"].max())
    latest = changes.loc[changes["target_month"] == latest_target]
    level_rank = {"ineligible": -1, "none": 0, "review": 1, "priority": 2}
    rows: list[dict[str, Any]] = []
    monthly_lookup = monthly.set_index(["equipment_alias", "month"])
    for alias, group in latest.groupby("equipment_alias", observed=True, sort=True):
        levels = group["screen_level"].astype(str).tolist()
        if all(level == "ineligible" for level in levels):
            overall = "ineligible"
        else:
            overall = max(levels, key=lambda value: level_rank[value])
        flagged = group.loc[
            group["screen_level"].isin(["review", "priority"]), "metric"
        ].astype(str).tolist()
        reference_month = str(group["reference_month"].iloc[0])
        target_month = str(group["target_month"].iloc[0])
        target_monthly = monthly_lookup.loc[(alias, target_month)]
        rows.append(
            {
                "equipment_alias": str(alias),
                "reference_month": reference_month,
                "target_month": target_month,
                "provisional": bool(group["provisional"].iloc[0]),
                "target_coverage_ratio": float(target_monthly["coverage_ratio"]),
                "screen_level": overall,
                "priority_metric_count": int((group["screen_level"] == "priority").sum()),
                "review_metric_count": int((group["screen_level"] == "review").sum()),
                "flagged_metrics": ";".join(flagged),
            }
        )
    return pd.DataFrame(rows).loc[:, list(LATEST_REVIEW_COLUMNS)].sort_values(
        "equipment_alias", kind="stable"
    ).reset_index(drop=True)


def _build_report(
    monthly: pd.DataFrame,
    changes: pd.DataFrame,
    latest: pd.DataFrame,
    config: ChangeReportConfig,
    *,
    input_daily_rows: int,
    input_monthly_rows: int,
) -> str:
    target_month = str(latest["target_month"].iloc[0])
    reference_month = str(latest["reference_month"].iloc[0])
    priority_count = int((latest["screen_level"] == "priority").sum())
    review_count = int((latest["screen_level"] == "review").sum())
    provisional = bool(latest["provisional"].any())
    max_scope_delta = int(monthly["trailing_scope_rows"].max())
    flagged_lines = [
        f"- {row.equipment_alias}: {row.screen_level} ({row.flagged_metrics or 'flagged metric 없음'})"
        for row in latest.itertuples(index=False)
        if row.screen_level in {"review", "priority"}
    ]
    flagged_text = "\n".join(flagged_lines) if flagged_lines else "- 최신 비교의 review/priority 후보 없음"
    return f"""# RTU 월별 상대 변화 점검 보고서

## 범위

- 입력: metadata-bound 일별 valid-window 요약 **{input_daily_rows:,}행**, 월별 all-window 노출 요약 **{input_monthly_rows:,}행**을 scope 분리 사용
- 출력 내부 가명 설비: **{latest['equipment_alias'].nunique()}개**, 월: **{monthly['month'].nunique()}개**, 연속 월 비교: **{changes[['reference_month', 'target_month']].drop_duplicates().shape[0]}개**
- 최신 비교: **{reference_month} → {target_month}**, provisional: **{str(provisional).lower()}**
- 월별 all-window와 일별 valid-window 분모의 최대 차이: **{max_scope_delta}행**; 이 차이를 지우거나 일별 노출률로 월별 값을 재구성하지 않는다.

## 최신 screening 결과

- priority 설비: **{priority_count}개**, review 설비: **{review_count}개**
{flagged_text}

세부 수치는 `monthly_equipment_diagnostics.csv`, `monthly_relative_changes.csv`,
`latest_equipment_review.csv`에 기록한다. 실제 숫자 산출물은 로컬·Git 제외다.

## 방법

- active power와 PF는 일별 합계/행 수의 월 가중 평균, risk는 일별 risk proxy의 행 수 가중 월 평균이다. 저역률·저전압 노출은 월별 all-window count/denominator를 그대로 사용한다.
- 변화는 percent(active power/risk) 또는 percentage point(PF/exposure)다. 기준값이 0에 가까운 percent 변화는 `change_defined=false`다.
- robust shift는 기준월 일별 valid-window 분포의 median 차이를 `max(1.4826×MAD, metric floor)`로 나눈 기술적 screening 크기다. exposure 행에서는 월별 all-window 변화와 별개의 **daily-valid exposure corroboration**이며 동일 scope의 표준화 통계가 아니다.
- review는 방향별 practical magnitude와 robust shift ≥ {config.review_robust_shift:g}를 동시에 요구한다. priority는 {config.priority_magnitude_factor:g}× magnitude와 robust shift ≥ {config.priority_robust_shift:g}를 요구한다. active power 방향은 좋음/나쁨이 아닌 context-only다.
- 월 coverage는 최소 {config.min_observed_days}일과 {config.min_coverage_ratio * 100:g}%를 모두 만족해야 하며, 최신 달력 미완료 월은 provisional이다.

## 해석·공개 제한

- 이 보고서는 정답 라벨 없는 **기술적 상대 변화 screening**이다. accuracy, precision/recall, false-positive rate, 고장 확률, 실제 에너지 효율, 규격 준수, 통계적 유의성 또는 인과를 추정하지 않는다.
- 단위는 `unconfirmed/native`이며 날씨·계절·운전 일정·부하·coverage·자기상관·다중 비교가 변화를 설명할 수 있다. 분석자 정의 threshold는 검증된 의사결정 한계가 아니다.
- `EQ-##`는 익명화가 아니라 출력 내부 가명이다. 저장소의 동반 추적 요약으로 실제 설비명에 재연결 가능하므로 linkage-safe하지 않으며 공개 릴리스·배포 승인을 받지 않았다.
"""


def _result_integrity_context(
    result_fields: Mapping[str, Any],
) -> dict[str, Any]:
    return json.loads(_canonical_json(result_fields))


def _canonical_result_integrity_sha256(
    context: Mapping[str, Any],
    tables: Sequence[tuple[str, pd.DataFrame]],
    report_markdown: str,
) -> str:
    digest = hashlib.sha256()
    digest.update(b"rtu-change-report-result-integrity-v1\0")
    digest.update(_canonical_json(context))
    for filename, frame in tables:
        payload = frame.to_csv(index=False, float_format="%.12g", lineterminator="\n").encode(
            "utf-8"
        )
        digest.update(filename.encode("utf-8") + b"\0" + payload)
    digest.update(CHANGE_REPORT_NAME.encode("utf-8") + b"\0")
    digest.update(report_markdown.encode("utf-8"))
    return digest.hexdigest()


def _integrity_context_from_values(
    *,
    config: ChangeReportConfig,
    input_daily_rows: int,
    input_monthly_rows: int,
    equipment_alias_count: int,
    analysis_code_version: str,
    analysis_config: Mapping[str, Any],
    unit_config: Mapping[str, Any],
    raw_source: Mapping[str, Any],
    scan_cache_fingerprint: str,
    daily_artifact: Mapping[str, Any],
    monthly_artifact: Mapping[str, Any],
    analysis_metadata_artifact: Mapping[str, Any],
    provenance: Mapping[str, Any],
) -> dict[str, Any]:
    return _result_integrity_context(
        {
            "config": config.to_dict(),
            "input_daily_rows": input_daily_rows,
            "input_monthly_rows": input_monthly_rows,
            "equipment_alias_count": equipment_alias_count,
            "analysis_code_version": analysis_code_version,
            "analysis_config": dict(analysis_config),
            "unit_config": dict(unit_config),
            "raw_source": dict(raw_source),
            "scan_cache_fingerprint": scan_cache_fingerprint,
            "daily_artifact": dict(daily_artifact),
            "monthly_artifact": dict(monthly_artifact),
            "analysis_metadata_artifact": dict(analysis_metadata_artifact),
            "provenance": dict(provenance),
        }
    )


def analyze_monthly_changes(
    change_input: ChangeReportInput,
    config: ChangeReportConfig = DEFAULT_CHANGE_REPORT_CONFIG,
    *,
    provenance: Mapping[str, Any],
) -> ChangeReportResult:
    """Compute deterministic aggregate-only monthly screening tables."""

    if not isinstance(change_input, ChangeReportInput):
        raise TypeError("change_input must be ChangeReportInput")
    if not isinstance(config, ChangeReportConfig):
        raise TypeError("config must be ChangeReportConfig")
    if not isinstance(provenance, Mapping):
        raise TypeError("provenance must be a mapping")
    monthly = _build_monthly_diagnostics(change_input, config)
    changes = _build_relative_changes(monthly, config)
    latest = _build_latest_review(monthly, changes)
    report = _build_report(
        monthly,
        changes,
        latest,
        config,
        input_daily_rows=len(change_input.daily),
        input_monthly_rows=len(change_input.monthly),
    )
    context = _integrity_context_from_values(
        config=config,
        input_daily_rows=len(change_input.daily),
        input_monthly_rows=len(change_input.monthly),
        equipment_alias_count=monthly["equipment_alias"].nunique(),
        analysis_code_version=change_input.analysis_code_version,
        analysis_config=change_input.analysis_config,
        unit_config=change_input.unit_config,
        raw_source=change_input.raw_source,
        scan_cache_fingerprint=change_input.scan_cache_fingerprint,
        daily_artifact=change_input.daily_artifact,
        monthly_artifact=change_input.monthly_artifact,
        analysis_metadata_artifact=change_input.analysis_metadata_artifact,
        provenance=provenance,
    )
    table_items = (
        ("monthly_equipment_diagnostics.csv", monthly),
        ("monthly_relative_changes.csv", changes),
        ("latest_equipment_review.csv", latest),
    )
    integrity = _canonical_result_integrity_sha256(context, table_items, report)
    result = ChangeReportResult(
        config=config,
        input_daily_rows=len(change_input.daily),
        input_monthly_rows=len(change_input.monthly),
        equipment_alias_count=int(monthly["equipment_alias"].nunique()),
        analysis_code_version=change_input.analysis_code_version,
        analysis_config=MappingProxyType(dict(change_input.analysis_config)),
        unit_config=MappingProxyType(dict(change_input.unit_config)),
        raw_source=MappingProxyType(dict(change_input.raw_source)),
        scan_cache_fingerprint=change_input.scan_cache_fingerprint,
        daily_artifact=MappingProxyType(dict(change_input.daily_artifact)),
        monthly_artifact=MappingProxyType(dict(change_input.monthly_artifact)),
        analysis_metadata_artifact=MappingProxyType(
            dict(change_input.analysis_metadata_artifact)
        ),
        provenance=MappingProxyType(dict(provenance)),
        monthly_equipment_diagnostics=monthly,
        monthly_relative_changes=changes,
        latest_equipment_review=latest,
        report_markdown=report,
        result_integrity_sha256=integrity,
    )
    validate_change_report(result)
    return result


def _expected_provenance_generator() -> dict[str, Any]:
    repository = Path(__file__).resolve().parent
    records: list[dict[str, str]] = []
    for path in CHANGE_REPORT_CODE_PATHS:
        resolved = path.resolve()
        try:
            display = resolved.relative_to(repository).as_posix()
        except ValueError:
            display = resolved.name
        records.append({"path": display, "sha256": sha256_file(resolved)})
    records.sort(key=lambda item: item["path"])
    canonical_records = json.dumps(
        records,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")
    return {
        "version": CHANGE_REPORT_CODE_VERSION,
        "code_sha256": hashlib.sha256(canonical_records).hexdigest(),
        "files": records,
    }


def _assert_close(actual: float, expected: float, label: str) -> None:
    if not math.isclose(actual, expected, rel_tol=1e-10, abs_tol=1e-10):
        raise AssertionError(f"{label} differs")


def _validate_monthly_table(result: ChangeReportResult) -> list[str]:
    frame = result.monthly_equipment_diagnostics
    aliases = [
        f"EQ-{index:02d}" for index in range(1, result.equipment_alias_count + 1)
    ]
    if sorted(frame["equipment_alias"].unique().tolist()) != aliases:
        raise AssertionError("monthly equipment pseudonyms differ")
    expected_order = frame.sort_values(
        ["equipment_alias", "month"], kind="stable"
    ).reset_index(drop=True)
    if not frame.reset_index(drop=True).equals(expected_order):
        raise AssertionError("monthly diagnostics are not alias/month sorted")
    if frame.duplicated(["equipment_alias", "month"]).any():
        raise AssertionError("monthly diagnostic keys are duplicated")
    month_sets = {
        alias: tuple(group["month"].astype(str))
        for alias, group in frame.groupby("equipment_alias", observed=True, sort=True)
    }
    if len(set(month_sets.values())) != 1:
        raise AssertionError("equipment month coverage differs")
    months = list(next(iter(month_sets.values())))
    if len(months) < 2 or any(
        not _months_are_consecutive(months[index - 1], months[index])
        for index in range(1, len(months))
    ):
        raise AssertionError("monthly diagnostic calendar is not consecutive")
    if len(frame) != len(aliases) * len(months):
        raise AssertionError("monthly diagnostic row count differs")
    scan_contract = dict(result.analysis_config).get("scan_contract")
    if not isinstance(scan_contract, dict):
        raise AssertionError("analysis scan contract is missing")
    interval_seconds = float(scan_contract.get("expected_interval_seconds", 0))
    if interval_seconds <= 0 or not math.isclose(
        86400 / interval_seconds, round(86400 / interval_seconds)
    ):
        raise AssertionError("analysis expected interval is invalid")
    expected_rows_per_day = int(round(86400 / interval_seconds))

    integer_columns = (
        "observed_days",
        "calendar_days",
        "daily_valid_rows",
        "monthly_all_rows",
        "trailing_scope_rows",
        "low_pf_rows",
        "low_voltage_rows",
    )
    for column in integer_columns:
        values = frame[column].to_numpy(dtype="float64")
        if not np.equal(values, np.rint(values)).all():
            raise AssertionError(f"monthly {column} must contain integers")
    for row in frame.itertuples(index=False):
        expected_calendar = calendar.monthrange(
            pd.Period(row.month, freq="M").year,
            pd.Period(row.month, freq="M").month,
        )[1]
        if row.calendar_days != expected_calendar:
            raise AssertionError("calendar-day count differs")
        expected_month_rows = row.calendar_days * expected_rows_per_day
        expected_date_coverage = min(row.observed_days / row.calendar_days, 1.0)
        expected_daily_coverage = min(row.daily_valid_rows / expected_month_rows, 1.0)
        expected_monthly_coverage = min(row.monthly_all_rows / expected_month_rows, 1.0)
        expected_coverage = min(
            expected_date_coverage,
            expected_daily_coverage,
            expected_monthly_coverage,
        )
        _assert_close(
            float(row.date_coverage_ratio),
            expected_date_coverage,
            "date coverage ratio",
        )
        _assert_close(
            float(row.daily_valid_coverage_ratio),
            expected_daily_coverage,
            "daily valid coverage ratio",
        )
        _assert_close(
            float(row.monthly_all_coverage_ratio),
            expected_monthly_coverage,
            "monthly all-window coverage ratio",
        )
        _assert_close(
            float(row.coverage_ratio),
            expected_coverage,
            "overall monthly coverage ratio",
        )
        expected_complete = bool(
            row.observed_days == row.calendar_days
            and row.daily_valid_rows >= expected_month_rows
            and row.monthly_all_rows >= expected_month_rows
        )
        if bool(row.month_complete) != expected_complete:
            raise AssertionError("month-complete flag differs")
        expected_eligible = (
            row.observed_days >= result.config.min_observed_days
            and row.coverage_ratio >= result.config.min_coverage_ratio
        )
        if bool(row.eligible) != expected_eligible:
            raise AssertionError("monthly eligibility flag differs")
        if row.monthly_all_rows < row.daily_valid_rows:
            raise AssertionError("monthly all-window rows are below daily valid rows")
        if row.trailing_scope_rows != row.monthly_all_rows - row.daily_valid_rows:
            raise AssertionError("monthly/daily scope delta differs")
        if not 0 <= row.low_pf_rows <= row.monthly_all_rows:
            raise AssertionError("monthly low-PF count is outside bounds")
        if not 0 <= row.low_voltage_rows <= row.monthly_all_rows:
            raise AssertionError("monthly low-voltage count is outside bounds")
        _assert_close(
            float(row.low_pf_exposure_pct),
            100 * row.low_pf_rows / row.monthly_all_rows,
            "monthly low-PF exposure",
        )
        _assert_close(
            float(row.low_voltage_exposure_pct),
            100 * row.low_voltage_rows / row.monthly_all_rows,
            "monthly low-voltage exposure",
        )
        for mad_column in (
            "active_power_daily_mad",
            "pf_daily_mad",
            "risk_daily_mad",
            "low_pf_daily_mad",
            "low_voltage_daily_mad",
        ):
            if float(getattr(row, mad_column)) < 0:
                raise AssertionError(f"{mad_column} cannot be negative")
    return months


def _validate_change_table(result: ChangeReportResult, months: Sequence[str]) -> None:
    frame = result.monthly_relative_changes
    expected_rows = (
        result.equipment_alias_count * (len(months) - 1) * len(METRIC_ORDER)
    )
    if len(frame) != expected_rows:
        raise AssertionError("relative-change row count differs")
    metric_order = {metric: index for index, metric in enumerate(METRIC_ORDER)}
    ordered = frame.assign(_metric_order=frame["metric"].map(metric_order)).sort_values(
        ["equipment_alias", "reference_month", "target_month", "_metric_order"],
        kind="stable",
    ).drop(columns="_metric_order").reset_index(drop=True)
    if not frame.reset_index(drop=True).equals(ordered):
        raise AssertionError("relative-change rows are not deterministically sorted")
    if frame.duplicated(
        ["equipment_alias", "reference_month", "target_month", "metric"]
    ).any():
        raise AssertionError("relative-change keys are duplicated")
    monthly = result.monthly_equipment_diagnostics.set_index(
        ["equipment_alias", "month"]
    )
    thresholds = dict(result.config.practical_thresholds)
    floors = dict(result.config.robust_scale_floors)
    latest_month = months[-1]
    for row in frame.itertuples(index=False):
        if row.metric not in METRIC_ORDER:
            raise AssertionError("relative-change metric differs")
        if not _months_are_consecutive(row.reference_month, row.target_month):
            raise AssertionError("relative-change months are not consecutive")
        reference = monthly.loc[(row.equipment_alias, row.reference_month)]
        target = monthly.loc[(row.equipment_alias, row.target_month)]
        kind, role, robust_basis, median_column, mad_column = _metric_spec(row.metric)
        if (
            row.change_kind != kind
            or row.metric_role != role
            or row.robust_shift_basis != robust_basis
        ):
            raise AssertionError("relative-change method identity differs")
        _assert_close(float(row.reference_value), float(reference[row.metric]), "reference value")
        _assert_close(float(row.target_value), float(target[row.metric]), "target value")
        if kind == "percent":
            defined = abs(float(reference[row.metric])) > result.config.reference_zero_epsilon
            change = (
                100
                * (float(target[row.metric]) - float(reference[row.metric]))
                / abs(float(reference[row.metric]))
                if defined
                else 0.0
            )
        else:
            defined = True
            change = float(target[row.metric]) - float(reference[row.metric])
        if bool(row.change_defined) != defined:
            raise AssertionError("relative-change defined flag differs")
        _assert_close(float(row.change_value), float(change), "relative-change value")
        if row.direction != _direction(
            change,
            defined=defined,
            epsilon=result.config.reference_zero_epsilon,
        ):
            raise AssertionError("relative-change direction differs")
        scale = max(
            1.4826 * float(reference[mad_column]),
            float(floors[row.metric]),
        )
        robust = abs(float(target[median_column]) - float(reference[median_column])) / scale
        _assert_close(float(row.robust_shift), robust, "robust shift")
        threshold = float(thresholds[row.metric])
        _assert_close(float(row.practical_threshold), threshold, "practical threshold")
        magnitude = bool(defined and _magnitude_exceeded(role, change, threshold))
        if bool(row.magnitude_exceeded) != magnitude:
            raise AssertionError("magnitude flag differs")
        eligible = bool(reference["eligible"] and target["eligible"])
        if bool(row.comparison_eligible) != eligible:
            raise AssertionError("comparison eligibility differs")
        provisional = bool(
            row.target_month == latest_month and not bool(target["month_complete"])
        )
        if bool(row.provisional) != provisional:
            raise AssertionError("provisional flag differs")
        priority_magnitude = bool(
            defined
            and _magnitude_exceeded(
                role,
                change,
                threshold * result.config.priority_magnitude_factor,
            )
        )
        if not eligible:
            level = "ineligible"
        elif priority_magnitude and robust >= result.config.priority_robust_shift:
            level = "priority"
        elif magnitude and robust >= result.config.review_robust_shift:
            level = "review"
        else:
            level = "none"
        if row.screen_level != level:
            raise AssertionError("screen level differs")

    for _, indices in frame.groupby(
        ["reference_month", "target_month", "metric"], observed=True, sort=False
    ).groups.items():
        group = frame.loc[indices]
        valid = group["comparison_eligible"] & group["change_defined"]
        values = group.loc[valid, "change_value"].to_numpy(dtype="float64")
        median = float(np.median(values)) if len(values) else 0.0
        for row_index in indices:
            row = frame.loc[row_index]
            _assert_close(float(row["fleet_median_change"]), median, "fleet median change")
            if not bool(row["comparison_eligible"] and row["change_defined"]):
                fraction = 0.0
            else:
                fraction = float(
                    np.mean(np.sign(values) == np.sign(float(row["change_value"])))
                ) if len(values) else 0.0
            _assert_close(
                float(row["fleet_same_direction_fraction"]),
                fraction,
                "fleet direction fraction",
            )


def validate_change_report(result: ChangeReportResult) -> None:
    """Fail closed on mutated, unsorted, or scientifically inconsistent results."""

    if not isinstance(result, ChangeReportResult):
        raise TypeError("result must be ChangeReportResult")
    if not isinstance(result.config, ChangeReportConfig):
        raise AssertionError("change-report configuration type differs")
    if result.input_daily_rows <= 0 or result.input_monthly_rows <= 0:
        raise AssertionError("change-report input row counts must be positive")
    if result.daily_artifact.get("rows") != result.input_daily_rows:
        raise AssertionError("daily input row count differs from its artifact")
    if result.monthly_artifact.get("rows") != result.input_monthly_rows:
        raise AssertionError("monthly input row count differs from its artifact")
    if result.daily_artifact.get("path") != DAILY_INPUT_NAME:
        raise AssertionError("daily artifact basename differs")
    if result.monthly_artifact.get("path") != MONTHLY_INPUT_NAME:
        raise AssertionError("monthly artifact basename differs")
    _require_sha256(result.scan_cache_fingerprint, "scan cache fingerprint")

    provenance = dict(result.provenance)
    if set(provenance) != {
        "schema_version",
        "generated_at_utc",
        "git",
        "source",
        "generator",
        "analysis_parameters",
        "runtime",
    }:
        raise AssertionError("change-report provenance fields differ")
    if provenance["schema_version"] != 1:
        raise AssertionError("change-report provenance schema differs")
    expected_generator = _expected_provenance_generator()
    if provenance["generator"] != expected_generator:
        raise AssertionError("change-report generator provenance differs")
    if provenance["analysis_parameters"] != result.config.to_dict():
        raise AssertionError("change-report config provenance differs")
    expected_source = {
        "file_name": DAILY_INPUT_NAME,
        "size_bytes": result.daily_artifact["bytes"],
        "sha256": result.daily_artifact["sha256"],
    }
    if provenance["source"] != expected_source:
        raise AssertionError("change-report provenance source differs")
    if tuple(result.monthly_equipment_diagnostics.columns) != MONTHLY_DIAGNOSTIC_COLUMNS:
        raise AssertionError("monthly diagnostic schema differs")
    if tuple(result.monthly_relative_changes.columns) != RELATIVE_CHANGE_COLUMNS:
        raise AssertionError("relative-change schema differs")
    if tuple(result.latest_equipment_review.columns) != LATEST_REVIEW_COLUMNS:
        raise AssertionError("latest review schema differs")
    numeric_frames = (
        result.monthly_equipment_diagnostics.select_dtypes(include=[np.number]),
        result.monthly_relative_changes.select_dtypes(include=[np.number]),
        result.latest_equipment_review.select_dtypes(include=[np.number]),
    )
    if any(not np.isfinite(frame.to_numpy(dtype="float64")).all() for frame in numeric_frames):
        raise AssertionError("change-report outputs contain non-finite values")
    months = _validate_monthly_table(result)
    _validate_change_table(result, months)
    expected_latest = _build_latest_review(
        result.monthly_equipment_diagnostics,
        result.monthly_relative_changes,
    )
    if not result.latest_equipment_review.reset_index(drop=True).equals(expected_latest):
        raise AssertionError("latest equipment review differs from change rows")
    expected_report = _build_report(
        result.monthly_equipment_diagnostics,
        result.monthly_relative_changes,
        result.latest_equipment_review,
        result.config,
        input_daily_rows=result.input_daily_rows,
        input_monthly_rows=result.input_monthly_rows,
    )
    if result.report_markdown != expected_report:
        raise AssertionError("monthly change report differs from validated tables")
    required_report_fragments = (
        "기술적 상대 변화 screening",
        "false-positive rate",
        "unconfirmed/native",
        "통계적 유의성",
        "익명화가 아니라",
        "재연결 가능",
        "공개 릴리스·배포 승인을 받지 않았다",
    )
    if any(fragment not in result.report_markdown for fragment in required_report_fragments):
        raise AssertionError("monthly change report omits required caveats")
    normalized_integrity = _require_sha256(
        result.result_integrity_sha256, "result integrity SHA-256"
    )
    context = _integrity_context_from_values(
        config=result.config,
        input_daily_rows=result.input_daily_rows,
        input_monthly_rows=result.input_monthly_rows,
        equipment_alias_count=result.equipment_alias_count,
        analysis_code_version=result.analysis_code_version,
        analysis_config=result.analysis_config,
        unit_config=result.unit_config,
        raw_source=result.raw_source,
        scan_cache_fingerprint=result.scan_cache_fingerprint,
        daily_artifact=result.daily_artifact,
        monthly_artifact=result.monthly_artifact,
        analysis_metadata_artifact=result.analysis_metadata_artifact,
        provenance=result.provenance,
    )
    current = _canonical_result_integrity_sha256(
        context,
        tuple(result.export_tables().items()),
        result.report_markdown,
    )
    if current != normalized_integrity or result.result_integrity_sha256 != normalized_integrity:
        raise AssertionError("change-report result integrity SHA-256 differs")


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
    payload = frame.to_csv(
        index=False,
        float_format="%.12g",
        lineterminator="\n",
    ).encode("utf-8")
    handle = tempfile.NamedTemporaryFile(
        mode="wb",
        prefix=f".{destination.name}.",
        suffix=".tmp",
        dir=destination.parent,
        delete=False,
    )
    temporary = Path(handle.name)
    try:
        with handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, destination)
        _fsync_directory(destination.parent)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise
    return {
        "path": destination.name,
        "rows": len(frame),
        "bytes": len(payload),
        "sha256": hashlib.sha256(payload).hexdigest(),
    }


def _atomic_write_text(text: str, destination: Path) -> dict[str, Any]:
    normalized = text if text.endswith("\n") else f"{text}\n"
    payload = normalized.encode("utf-8")
    handle = tempfile.NamedTemporaryFile(
        mode="wb",
        prefix=f".{destination.name}.",
        suffix=".tmp",
        dir=destination.parent,
        delete=False,
    )
    temporary = Path(handle.name)
    try:
        with handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, destination)
        _fsync_directory(destination.parent)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise
    return {
        "path": destination.name,
        "bytes": len(payload),
        "sha256": hashlib.sha256(payload).hexdigest(),
    }


def _atomic_write_json(payload: Mapping[str, Any], destination: Path) -> None:
    encoded = json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        indent=2,
        allow_nan=False,
    ).encode("utf-8") + b"\n"
    handle = tempfile.NamedTemporaryFile(
        mode="wb",
        prefix=f".{destination.name}.",
        suffix=".tmp",
        dir=destination.parent,
        delete=False,
    )
    temporary = Path(handle.name)
    try:
        with handle:
            handle.write(encoded)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, destination)
        _fsync_directory(destination.parent)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise


def _verify_result_source_current(
    result: ChangeReportResult,
    paths: ChangeReportPaths,
) -> None:
    current_metadata = _hash_artifact(paths.analysis_metadata_path)
    current_daily = _hash_artifact(paths.daily_metrics_path, include_rows=True)
    current_monthly = _hash_artifact(paths.monthly_exposure_path, include_rows=True)
    if current_metadata != dict(result.analysis_metadata_artifact):
        raise RuntimeError("analysis metadata changed after report computation")
    if current_daily != dict(result.daily_artifact):
        raise RuntimeError("daily metrics changed after report computation")
    if current_monthly != dict(result.monthly_artifact):
        raise RuntimeError("monthly exposure changed after report computation")


def _output_storage_policy(output_dir: Path) -> dict[str, bool]:
    """Require repository-local real reports to be covered by Git ignore."""

    repository = Path(__file__).resolve().parent
    resolved = output_dir.resolve()
    try:
        relative = resolved.relative_to(repository)
    except ValueError:
        return {
            "output_directory_git_ignored": False,
            "output_directory_outside_repository": True,
        }
    if not relative.parts:
        raise ValueError("change-report output cannot be the repository root")
    probe = (relative / "contract-probe").as_posix()
    ignored = subprocess.run(
        ["git", "check-ignore", "--quiet", probe],
        cwd=repository,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    if ignored.returncode != 0:
        raise ValueError(
            "repository-local change-report output must be covered by Git ignore"
        )
    return {
        "output_directory_git_ignored": True,
        "output_directory_outside_repository": False,
    }


def _export_change_report_current_source(
    result: ChangeReportResult,
    paths: ChangeReportPaths,
) -> dict[str, dict[str, Any]]:
    storage_policy = _output_storage_policy(paths.output_dir)
    paths.output_dir.mkdir(parents=True, exist_ok=True)
    with _change_report_output_lock(paths.output_dir):
        paths.metadata_path.unlink(missing_ok=True)
        records: dict[str, dict[str, Any]] = {}
        for filename, frame in result.export_tables().items():
            records[filename] = _atomic_write_csv(
                frame, paths.output_dir / filename
            )
        records[CHANGE_REPORT_NAME] = _atomic_write_text(
            result.report_markdown,
            paths.output_dir / CHANGE_REPORT_NAME,
        )

        methods = {
            "input_scope": {
                "daily": "valid-window daily aggregate",
                "monthly_exposure": "all-window monthly aggregate",
            },
            "active_power_monthly": "sum(active_power_sum) / sum(daily valid rows)",
            "pf_monthly": "sum(pf_sum) / sum(daily valid rows)",
            "risk_monthly": "daily risk proxy weighted by daily valid rows",
            "exposure_monthly": "canonical monthly all-window count / denominator",
            "coverage": "minimum of calendar-date, daily-valid-row, and monthly-all-row coverage",
            "change": "percent for active power/risk; percentage point for PF/exposure",
            "robust_shift": "absolute daily-valid median shift / max(1.4826 * reference MAD, metric floor)",
            "exposure_robust_basis": "daily-valid exposure corroboration, not same-scope standardization",
            "screening": "directional practical magnitude plus robust-shift threshold",
            "active_power_direction": "context-only; neither increase nor decrease implies deterioration",
        }
        privacy = {
            "equipment_alias_strategy": "sorted-private-name-to-EQ-index",
            "alias_scope": "output-local pseudonymization",
            "anonymous_or_linkage_safe": False,
            "exports_raw_equipment_names": False,
            "exports_day_timestamps": False,
            "repository_context_linkability": True,
            "public_release_safe": False,
            **storage_policy,
        }
        fingerprint_payload = {
            "schema_version": CHANGE_REPORT_SCHEMA_VERSION,
            "code_version": CHANGE_REPORT_CODE_VERSION,
            "generator_code_sha256": result.provenance["generator"]["code_sha256"],
            "runtime": result.provenance["runtime"],
            "source": {
                "analysis_code_version": result.analysis_code_version,
                "raw_source_sha256": result.raw_source["sha256"],
                "scan_cache_fingerprint": result.scan_cache_fingerprint,
                "daily_sha256": result.daily_artifact["sha256"],
                "monthly_sha256": result.monthly_artifact["sha256"],
            },
            "analysis_config": dict(result.analysis_config),
            "unit_config": dict(result.unit_config),
            "config": result.config.to_dict(),
            "methods": methods,
            "privacy": privacy,
        }
        fingerprint = _canonical_fingerprint(fingerprint_payload)
        latest = result.latest_equipment_review
        metadata = {
            "schema_version": CHANGE_REPORT_SCHEMA_VERSION,
            "change_report_code_version": CHANGE_REPORT_CODE_VERSION,
            "generated_at_utc": result.provenance["generated_at_utc"],
            "provenance": dict(result.provenance),
            "upstream": {
                "analysis_code_version": result.analysis_code_version,
                "analysis_config": dict(result.analysis_config),
                "unit_config": dict(result.unit_config),
                "raw_source": dict(result.raw_source),
                "scan_cache_fingerprint": result.scan_cache_fingerprint,
                "analysis_metadata": dict(result.analysis_metadata_artifact),
                "daily_metrics": dict(result.daily_artifact),
                "monthly_exposure": dict(result.monthly_artifact),
            },
            "config": result.config.to_dict(),
            "methods": methods,
            "privacy": privacy,
            "change_report_fingerprint": fingerprint,
            "result_integrity_sha256": result.result_integrity_sha256,
            "interpretation": {
                "scope": "label-free descriptive relative-change screening",
                "caveat": INTERPRETATION_CAVEAT,
                "statistical_significance_estimated": False,
                "fault_or_efficiency_estimated": False,
            },
            "results": {
                "input_daily_rows": result.input_daily_rows,
                "input_monthly_rows": result.input_monthly_rows,
                "equipment_aliases": result.equipment_alias_count,
                "monthly_rows": len(result.monthly_equipment_diagnostics),
                "relative_change_rows": len(result.monthly_relative_changes),
                "latest_review_rows": len(latest),
                "latest_priority_equipment": int(
                    (latest["screen_level"] == "priority").sum()
                ),
                "latest_review_equipment": int(
                    (latest["screen_level"] == "review").sum()
                ),
                "latest_provisional": bool(latest["provisional"].any()),
            },
            "artifacts": records,
        }
        _atomic_write_json(metadata, paths.metadata_path)
        return records


def export_change_report(
    result: ChangeReportResult,
    paths: ChangeReportPaths,
) -> dict[str, dict[str, Any]]:
    """Validate the result, recheck sources under SH, and commit under EX."""

    if not isinstance(result, ChangeReportResult):
        raise TypeError("result must be ChangeReportResult")
    if not isinstance(paths, ChangeReportPaths):
        raise TypeError("paths must be ChangeReportPaths")
    validate_change_report(result)
    with _analysis_source_lock(paths):
        _verify_result_source_current(result, paths)
        return _export_change_report_current_source(result, paths)


def run_change_report(
    paths: ChangeReportPaths,
    config: ChangeReportConfig = DEFAULT_CHANGE_REPORT_CONFIG,
) -> ChangeReportResult:
    """Load aggregate inputs, compute screening tables, and commit local outputs."""

    with _analysis_source_lock(paths):
        change_input = _load_change_report_input_unlocked(paths, config)
        provenance = build_provenance(
            data_path=paths.daily_metrics_path,
            known_data_sha256=str(change_input.daily_artifact["sha256"]),
            code_paths=CHANGE_REPORT_CODE_PATHS,
            code_version=CHANGE_REPORT_CODE_VERSION,
            analysis_parameters=config.to_dict(),
            runtime_packages={"numpy": "numpy", "pandas": "pandas"},
            repository_path=Path(__file__).resolve().parent,
        )
    result = analyze_monthly_changes(change_input, config, provenance=provenance)
    export_change_report(result, paths)
    return result


def _parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    defaults = default_change_report_paths()
    parser = argparse.ArgumentParser(
        description="Generate a local-only monthly relative-change screening report."
    )
    parser.add_argument(
        "--analysis-metadata-path",
        type=Path,
        default=defaults.analysis_metadata_path,
    )
    parser.add_argument(
        "--daily-metrics-path", type=Path, default=defaults.daily_metrics_path
    )
    parser.add_argument(
        "--monthly-exposure-path",
        type=Path,
        default=defaults.monthly_exposure_path,
    )
    parser.add_argument("--output-dir", type=Path, default=defaults.output_dir)
    return parser.parse_args(argv)


def cli(argv: Sequence[str] | None = None) -> int:
    """CLI entrypoint with one direct-identifier-free JSON summary on stdout."""

    args = _parse_args(argv)
    paths = ChangeReportPaths(
        analysis_metadata_path=args.analysis_metadata_path,
        daily_metrics_path=args.daily_metrics_path,
        monthly_exposure_path=args.monthly_exposure_path,
        output_dir=args.output_dir,
    )
    result = run_change_report(paths)
    summary = {
        "artifacts": 4,
        "change_report_code_version": CHANGE_REPORT_CODE_VERSION,
        "change_report_schema_version": CHANGE_REPORT_SCHEMA_VERSION,
        "equipment_aliases": result.equipment_alias_count,
        "input_daily_rows": result.input_daily_rows,
        "input_monthly_rows": result.input_monthly_rows,
        "latest_review_rows": len(result.latest_equipment_review),
        "monthly_rows": len(result.monthly_equipment_diagnostics),
        "relative_change_rows": len(result.monthly_relative_changes),
    }
    print(json.dumps(summary, ensure_ascii=False, sort_keys=True, allow_nan=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(cli())
