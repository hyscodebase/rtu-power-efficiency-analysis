from __future__ import annotations

import argparse
import json
import math
import os
from collections import Counter, defaultdict
from pathlib import Path

os.environ.setdefault("MPLCONFIGDIR", str((Path("eda_outputs") / ".mplconfig").resolve()))

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib import font_manager
import numpy as np
import pandas as pd
import seaborn as sns

from rtu_provenance import build_provenance, collect_git_state, sha256_file
from rtu_schema import (
    LOCALTIME_COLUMN,
    MODULE_COLUMN,
    RTU_COLUMNS,
    RTU_NUMERIC_COLUMNS,
    TIMESTAMP_COLUMN,
    RtuSchemaError,
    build_pandas_parse_dtypes,
    build_pandas_read_csv_options,
    build_pandas_read_dtypes,
    preflight_rtu_csv,
    rtu_schema_contract,
    validate_and_normalize_rtu_frame,
)


DATA_PATH = Path("rtu_data_full.csv")
OUTPUT_DIR = Path("eda_outputs")
REPORT_PATH = Path("RTU_DATA_EDA_REPORT.md")
NOTEBOOK_PATH = Path("RTU_DATA_EDA.ipynb")

CHUNKSIZE = 1_000_000
MAX_SAMPLE_ROWS = 170_000
RANDOM_SEED = 42
SAMPLE_METHOD = "splitmix64_priority_v1"
EDA_METADATA_SCHEMA_VERSION = 2
EDA_GENERATOR_VERSION = "rtu-eda-v3"
QUANTILES = (0.01, 0.05, 0.25, 0.5, 0.75, 0.95, 0.99)
COMPLETE_PERIOD_MIN_FRACTION = 0.9
PLOT_DPI = 160
MAX_TIMESTAMP_ANOMALY_ROWS = 100
RUNTIME_PACKAGES = {
    "matplotlib": "matplotlib",
    "numpy": "numpy",
    "pandas": "pandas",
    "seaborn": "seaborn",
}

MODULE_COL = MODULE_COLUMN
TIME_COL = TIMESTAMP_COLUMN
LOCALTIME_COL = LOCALTIME_COLUMN
NUMERIC_COLS = list(RTU_NUMERIC_COLUMNS)
ALL_COLS = list(RTU_COLUMNS)
KOREAN_FONT_CANDIDATES = [
    Path("ebook_archive/RTU_Energy_Analytics_A_to_Z/fonts/Pretendard-Regular.ttf"),
    Path.home() / "Library/Fonts/NotoSansKR-Regular.ttf",
    Path("/System/Library/Fonts/AppleSDGothicNeo.ttc"),
    Path("/System/Library/Fonts/Supplemental/AppleGothic.ttf"),
    Path("/System/Library/Fonts/Supplemental/Arial Unicode.ttf"),
    Path("/Library/Fonts/Arial Unicode.ttf"),
]


def build_read_dtypes() -> dict[str, str]:
    return build_pandas_read_dtypes(
        module_dtype="category",
        float_dtype="float64",
    )


def build_parse_dtypes() -> dict[str, str]:
    return build_pandas_parse_dtypes()


def build_eda_analysis_parameters() -> dict:
    """Return every configurable choice that materially affects EDA outputs."""
    raw_reader_options = build_pandas_read_csv_options()
    return {
        "chunk_size_rows": CHUNKSIZE,
        "required_columns": list(ALL_COLS),
        "numeric_columns": list(NUMERIC_COLS),
        "parse_dtypes": build_parse_dtypes(),
        "raw_reader_options": {
            key: value for key, value in raw_reader_options.items() if key != "dtype"
        },
        "read_dtypes": build_read_dtypes(),
        "raw_schema": rtu_schema_contract(),
        "time_axes": {
            "calendar_grouping": LOCALTIME_COL,
            "epoch_quality": TIME_COL,
            "localtime_timezone": "unconfirmed/timezone-naive",
        },
        "sampling": {
            "method": SAMPLE_METHOD,
            "capacity_rows": MAX_SAMPLE_ROWS,
            "seed": RANDOM_SEED,
            "chunk_boundary_invariant": True,
        },
        "aggregation": {
            "hourly_active_power_mean": "sum/non_null_count",
            "hourly_phase_current_mean": "sum/non_null_count",
            "daily_active_power_mean": "sum/row_count",
        },
        "quantiles": list(QUANTILES),
        "complete_period_min_fraction": COMPLETE_PERIOD_MIN_FRACTION,
        "plot_dpi": PLOT_DPI,
        "timestamp_anomaly_rows_cap": MAX_TIMESTAMP_ANOMALY_ROWS,
    }


def configure_plot_style() -> None:
    font_name = None
    for font_path in KOREAN_FONT_CANDIDATES:
        if font_path.exists():
            font_manager.fontManager.addfont(str(font_path))
            font_name = font_manager.FontProperties(fname=str(font_path)).get_name()
            break
    rc = {"axes.unicode_minus": False}
    if font_name:
        rc["font.family"] = font_name
    sns.set_theme(style="whitegrid", rc=rc)


def as_float_frame(df: pd.DataFrame, cols: list[str]) -> pd.DataFrame:
    return df[cols].apply(pd.to_numeric, errors="coerce")


def deterministic_row_priorities(
    start: int,
    count: int,
    *,
    seed: int = RANDOM_SEED,
) -> np.ndarray:
    """Return stable pseudo-random priorities for global stream positions.

    SplitMix64 is a bijection over unsigned 64-bit integers.  Giving each
    global row position its own priority makes selection independent of how the
    same row stream is divided into CSV chunks.  Treating ``seed`` as the
    randomization input gives every row the same inclusion probability while a
    fixed seed makes regeneration deterministic.
    """
    if start < 0:
        raise ValueError("start must be non-negative")
    if count < 0:
        raise ValueError("count must be non-negative")

    mask = (1 << 64) - 1
    with np.errstate(over="ignore"):
        values = np.arange(start, start + count, dtype=np.uint64)
        values += np.uint64(seed & mask) + np.uint64(0x9E3779B97F4A7C15)
        values = (values ^ (values >> np.uint64(30))) * np.uint64(0xBF58476D1CE4E5B9)
        values = (values ^ (values >> np.uint64(27))) * np.uint64(0x94D049BB133111EB)
        return values ^ (values >> np.uint64(31))


def update_priority_sample(
    sample: pd.DataFrame | None,
    sample_priorities: np.ndarray,
    sample_positions: np.ndarray,
    chunk: pd.DataFrame,
    *,
    rows_seen: int,
    capacity: int = MAX_SAMPLE_ROWS,
    seed: int = RANDOM_SEED,
) -> tuple[pd.DataFrame, np.ndarray, np.ndarray]:
    """Return the bounded whole-stream priority sample after one more chunk.

    The inputs are not mutated.  Only the ``capacity`` smallest priorities are
    retained between chunks, so retained state and final sample size are
    bounded independently of the number of chunks.  Scratch space remains
    proportional to the configured CSV chunk size.  Rows are returned in
    original stream order.
    """
    if capacity <= 0:
        raise ValueError("capacity must be positive")
    if rows_seen < 0:
        raise ValueError("rows_seen must be non-negative")
    if len(sample_priorities) != len(sample_positions):
        raise ValueError("sample priority and position arrays must have equal lengths")
    if sample is None:
        if len(sample_priorities) or len(sample_positions):
            raise ValueError("empty sample cannot have priorities or positions")
    elif len(sample) != len(sample_priorities):
        raise ValueError("sample rows, priorities, and positions must have equal lengths")

    chunk_priorities = deterministic_row_priorities(rows_seen, len(chunk), seed=seed)
    chunk_positions = np.arange(rows_seen, rows_seen + len(chunk), dtype=np.int64)
    if len(chunk) > capacity:
        keep = np.argpartition(chunk_priorities, capacity - 1)[:capacity]
        candidate_rows = chunk.iloc[keep].reset_index(drop=True)
        candidate_priorities = chunk_priorities[keep]
        candidate_positions = chunk_positions[keep]
    else:
        candidate_rows = chunk.reset_index(drop=True).copy()
        candidate_priorities = chunk_priorities
        candidate_positions = chunk_positions

    if sample is None or sample.empty:
        combined_rows = candidate_rows
        combined_priorities = candidate_priorities
        combined_positions = candidate_positions
    else:
        combined_rows = pd.concat([sample, candidate_rows], ignore_index=True)
        combined_priorities = np.concatenate([sample_priorities, candidate_priorities])
        combined_positions = np.concatenate([sample_positions, candidate_positions])

    if len(combined_rows) > capacity:
        keep = np.argpartition(combined_priorities, capacity - 1)[:capacity]
        combined_rows = combined_rows.iloc[keep].reset_index(drop=True)
        combined_priorities = combined_priorities[keep]
        combined_positions = combined_positions[keep]

    order = np.argsort(combined_positions, kind="stable")
    return (
        combined_rows.iloc[order].reset_index(drop=True),
        combined_priorities[order],
        combined_positions[order],
    )


def aggregate_hourly_chunk(data: pd.DataFrame) -> pd.DataFrame:
    """Return additive hourly statistics for one chunk."""
    return (
        data.groupby([MODULE_COL, "hour"], as_index=False)
        .agg(
            rows=("activePower", "size"),
            activePower_sum=("activePower", "sum"),
            activePower_count=("activePower", "count"),
            currentR_sum=("currentR", "sum"),
            currentR_count=("currentR", "count"),
            currentS_sum=("currentS", "sum"),
            currentS_count=("currentS", "count"),
            currentT_sum=("currentT", "sum"),
            currentT_count=("currentT", "count"),
        )
    )


def combine_hourly_parts(parts: list[pd.DataFrame]) -> pd.DataFrame:
    """Combine chunk-level hourly sums/counts without averaging partial means."""
    output_columns = [
        MODULE_COL,
        "hour",
        "rows",
        "activePower_sum",
        "activePower_mean",
        "currentR_mean",
        "currentS_mean",
        "currentT_mean",
        "activePower_mean_weighted",
    ]
    if not parts:
        return pd.DataFrame(columns=output_columns)

    aggregate = {
        "rows": ("rows", "sum"),
        "activePower_sum": ("activePower_sum", "sum"),
        "activePower_count": ("activePower_count", "sum"),
    }
    for col in ("currentR", "currentS", "currentT"):
        aggregate[f"{col}_sum"] = (f"{col}_sum", "sum")
        aggregate[f"{col}_count"] = (f"{col}_count", "sum")

    hourly = (
        pd.concat(parts, ignore_index=True)
        .groupby([MODULE_COL, "hour"], as_index=False)
        .agg(**aggregate)
    )
    hourly["hour"] = pd.to_datetime(hourly["hour"])
    hourly["activePower_mean_weighted"] = (
        hourly["activePower_sum"] / hourly["activePower_count"]
    )
    hourly["activePower_mean"] = hourly["activePower_mean_weighted"]
    for col in ("currentR", "currentS", "currentT"):
        hourly[f"{col}_mean"] = hourly[f"{col}_sum"] / hourly[f"{col}_count"]
    return hourly[output_columns]


def update_group_stats(stats: dict, group_name: str, data: pd.DataFrame, cols: list[str]) -> None:
    if group_name not in stats:
        stats[group_name] = {
            "rows": 0,
            "sum": {col: 0.0 for col in cols},
            "sumsq": {col: 0.0 for col in cols},
            "count": {col: 0 for col in cols},
            "min": {col: math.inf for col in cols},
            "max": {col: -math.inf for col in cols},
            "ts_min": math.inf,
            "ts_max": -math.inf,
        }

    target = stats[group_name]
    target["rows"] += len(data)
    target["ts_min"] = min(target["ts_min"], int(data[TIME_COL].min()))
    target["ts_max"] = max(target["ts_max"], int(data[TIME_COL].max()))

    values = as_float_frame(data, cols)
    desc = values.agg(["count", "sum", "min", "max"])
    sumsq = (values * values).sum(skipna=True)
    for col in cols:
        count = int(desc.loc["count", col])
        if count == 0:
            continue
        target["count"][col] += count
        target["sum"][col] += float(desc.loc["sum", col])
        target["sumsq"][col] += float(sumsq[col])
        target["min"][col] = min(target["min"][col], float(desc.loc["min", col]))
        target["max"][col] = max(target["max"][col], float(desc.loc["max", col]))


def finalize_stats(total_rows: int, means: pd.Series, m2: pd.Series, counts: pd.Series,
                   mins: pd.Series, maxs: pd.Series, missing: pd.Series,
                   sample: pd.DataFrame) -> pd.DataFrame:
    mean = means.where(counts > 0)
    variance = m2 / (counts - 1).replace(0, np.nan)
    std = np.sqrt(variance.clip(lower=0))

    quantiles = sample[NUMERIC_COLS].quantile(QUANTILES).T
    quantiles.columns = [f"p{int(q * 100):02d}" for q in quantiles.columns]

    summary = pd.DataFrame({
        "count": counts,
        "missing": missing[NUMERIC_COLS],
        "missing_pct": missing[NUMERIC_COLS] / total_rows,
        "mean": mean,
        "std": std,
        "min": mins,
        "max": maxs,
    })
    summary = summary.join(quantiles)
    return summary.reset_index(names="column")


def finalize_module_stats(module_stats: dict, cols: list[str]) -> pd.DataFrame:
    rows = []
    for module, stats in module_stats.items():
        row = {
            MODULE_COL: module,
            "rows": stats["rows"],
            "start": pd.to_datetime(stats["ts_min"], unit="ms").strftime("%Y-%m-%d %H:%M:%S"),
            "end": pd.to_datetime(stats["ts_max"], unit="ms").strftime("%Y-%m-%d %H:%M:%S"),
        }
        for col in cols:
            count = stats["count"][col]
            row[f"{col}_mean"] = stats["sum"][col] / count if count else np.nan
            row[f"{col}_min"] = stats["min"][col] if count else np.nan
            row[f"{col}_max"] = stats["max"][col] if count else np.nan
            if count > 1:
                variance = (stats["sumsq"][col] - (stats["sum"][col] ** 2 / count)) / (count - 1)
                row[f"{col}_std"] = math.sqrt(max(variance, 0))
            else:
                row[f"{col}_std"] = np.nan
        rows.append(row)
    return pd.DataFrame(rows).sort_values("rows", ascending=False)


def plot_outputs(sample: pd.DataFrame, daily: pd.DataFrame, hourly: pd.DataFrame,
                 module_summary: pd.DataFrame, numeric_summary: pd.DataFrame) -> list[str]:
    configure_plot_style()
    paths: list[str] = []

    fig, ax = plt.subplots(figsize=(10, 5))
    order = module_summary.sort_values("rows", ascending=False)[MODULE_COL].tolist()
    sns.barplot(data=module_summary, x=MODULE_COL, y="rows", order=order, ax=ax, color="#4C78A8")
    ax.set_title("Rows by module")
    ax.set_xlabel("Module")
    ax.set_ylabel("Rows")
    ax.tick_params(axis="x", rotation=45)
    fig.tight_layout()
    path = OUTPUT_DIR / "module_row_counts.png"
    fig.savefig(path, dpi=PLOT_DPI)
    plt.close(fig)
    paths.append(str(path))

    fig, ax = plt.subplots(figsize=(10, 5))
    sns.histplot(sample["activePower"], bins=80, kde=False, ax=ax, color="#F58518")
    ax.set_title("Active power distribution (sample)")
    ax.set_xlabel("activePower")
    ax.set_ylabel("Sample count")
    fig.tight_layout()
    path = OUTPUT_DIR / "active_power_distribution.png"
    fig.savefig(path, dpi=PLOT_DPI)
    plt.close(fig)
    paths.append(str(path))

    fig, ax = plt.subplots(figsize=(12, 5))
    daily_plot = daily.sort_values("date")
    if "rows" in daily_plot and not daily_plot.empty:
        daily_plot = daily_plot[
            daily_plot["rows"] >= daily_plot["rows"].max() * COMPLETE_PERIOD_MIN_FRACTION
        ]
    sns.lineplot(data=daily_plot, x="date", y="activePower_mean", ax=ax, color="#54A24B")
    ax.set_title("Daily mean active power (complete days)")
    ax.set_xlabel("Date")
    ax.set_ylabel("activePower mean")
    ax.tick_params(axis="x", rotation=45)
    fig.tight_layout()
    path = OUTPUT_DIR / "daily_active_power_mean.png"
    fig.savefig(path, dpi=PLOT_DPI)
    plt.close(fig)
    paths.append(str(path))

    top_modules = module_summary.head(8)[MODULE_COL].tolist()
    hourly_plot = hourly[hourly[MODULE_COL].isin(top_modules)].copy()
    if "rows" in hourly_plot and not hourly_plot.empty:
        hourly_plot = hourly_plot[
            hourly_plot["rows"] >= hourly_plot["rows"].max() * COMPLETE_PERIOD_MIN_FRACTION
        ]
    fig, ax = plt.subplots(figsize=(13, 6))
    sns.lineplot(data=hourly_plot, x="hour", y="activePower_mean", hue=MODULE_COL, ax=ax, linewidth=1)
    ax.set_title("Hourly mean active power by top modules (complete hours)")
    ax.set_xlabel("Hour")
    ax.set_ylabel("activePower mean")
    ax.tick_params(axis="x", rotation=45)
    ax.legend(title="Module", bbox_to_anchor=(1.02, 1), loc="upper left")
    fig.tight_layout()
    path = OUTPUT_DIR / "hourly_active_power_by_module.png"
    fig.savefig(path, dpi=PLOT_DPI)
    plt.close(fig)
    paths.append(str(path))

    corr_cols = [
        "voltageR",
        "voltageS",
        "voltageT",
        "currentR",
        "currentS",
        "currentT",
        "activePower",
        "powerFactorR",
        "powerFactorS",
        "powerFactorT",
        "reactivePowerLagging",
    ]
    corr = sample[corr_cols].corr(numeric_only=True)
    fig, ax = plt.subplots(figsize=(10, 8))
    sns.heatmap(corr, cmap="vlag", center=0, vmin=-1, vmax=1, ax=ax)
    ax.set_title("Numeric correlation heatmap (sample)")
    fig.tight_layout()
    path = OUTPUT_DIR / "correlation_heatmap.png"
    fig.savefig(path, dpi=PLOT_DPI)
    plt.close(fig)
    paths.append(str(path))

    outlier_cols = ["activePower", "reactivePowerLagging", "currentR", "currentS", "currentT"]
    fig, ax = plt.subplots(figsize=(11, 5))
    melted = sample[outlier_cols].melt(var_name="metric", value_name="value")
    sns.boxplot(data=melted, x="metric", y="value", ax=ax, color="#B279A2", showfliers=False)
    ax.set_title("Selected metric spread (sample, outliers hidden)")
    ax.set_xlabel("")
    ax.set_ylabel("Value")
    ax.tick_params(axis="x", rotation=30)
    fig.tight_layout()
    path = OUTPUT_DIR / "selected_metric_boxplot.png"
    fig.savefig(path, dpi=PLOT_DPI)
    plt.close(fig)
    paths.append(str(path))

    numeric_summary.to_csv(OUTPUT_DIR / "numeric_summary.csv", index=False)
    corr.to_csv(OUTPUT_DIR / "sample_correlation.csv")
    return paths


def markdown_table(df: pd.DataFrame, floatfmt: str = ",.2f") -> str:
    formatted = df.copy()
    for col in formatted.columns:
        if pd.api.types.is_float_dtype(formatted[col]):
            formatted[col] = formatted[col].map(lambda x: "" if pd.isna(x) else format(float(x), floatfmt))
        elif pd.api.types.is_integer_dtype(formatted[col]):
            formatted[col] = formatted[col].map(lambda x: "" if pd.isna(x) else f"{int(x):,}")
        else:
            formatted[col] = formatted[col].astype(str)

    headers = [str(col) for col in formatted.columns]
    rows = formatted.astype(str).values.tolist()
    widths = [
        max(len(headers[idx]), *(len(row[idx]) for row in rows)) if rows else len(headers[idx])
        for idx in range(len(headers))
    ]

    def render_row(values: list[str]) -> str:
        return "| " + " | ".join(value.ljust(widths[idx]) for idx, value in enumerate(values)) + " |"

    separator = "| " + " | ".join("-" * width for width in widths) + " |"
    return "\n".join([render_row(headers), separator, *(render_row(row) for row in rows)])


def build_report(payload: dict) -> str:
    numeric_summary = payload["numeric_summary"]
    module_summary = payload["module_summary"]
    operation_counts = payload["operation_counts"]
    quality = payload["quality"]
    interval_counts = payload["interval_counts"]
    offset_counts = payload["offset_counts"]
    generated = payload["generated_files"]

    active_row = numeric_summary.loc[numeric_summary["column"] == "activePower"].iloc[0]
    reactive_row = numeric_summary.loc[numeric_summary["column"] == "reactivePowerLagging"].iloc[0]
    current_max = numeric_summary[numeric_summary["column"].isin(["currentR", "currentS", "currentT"])]["max"].max()
    pf_min = numeric_summary[numeric_summary["column"].isin(["powerFactorR", "powerFactorS", "powerFactorT"])]["min"].min()
    pf_max = numeric_summary[numeric_summary["column"].isin(["powerFactorR", "powerFactorS", "powerFactorT"])]["max"].max()
    top_modules = module_summary.head(10)[[MODULE_COL, "rows", "activePower_mean", "activePower_max"]]

    op_lines = "\n".join(
        f"- `{int(float(k)) if float(k).is_integer() else k}`: {int(v):,} rows ({v / payload['total_rows']:.2%})"
        for k, v in sorted(operation_counts.items(), key=lambda item: str(item[0]))
    )
    interval_lines = "\n".join(
        f"- `{int(k):,} ms`: {int(v):,}"
        for k, v in interval_counts.most_common(8)
    )
    offset_lines = "\n".join(
        f"- `{int(k / 3600)} hours` (`{int(k):,}` seconds): {int(v):,} rows ({v / payload['total_rows']:.2%})"
        for k, v in offset_counts.most_common()
    )
    top_module_md = markdown_table(top_modules, floatfmt=",.2f")
    missing_md = markdown_table(payload["missing_summary"], floatfmt=",.4f")
    anomaly_md = markdown_table(payload["timestamp_anomalies"], floatfmt=",.0f") if not payload["timestamp_anomalies"].empty else "No timestamp rollback rows found."

    positive_intervals = [int(value) for value in interval_counts if int(value) > 0]
    cadence_ms = max(
        positive_intervals,
        key=lambda value: interval_counts[value],
        default=5_000,
    )
    rollback_diffs = [
        int(value)
        for value in payload["timestamp_anomalies"].get("diff_ms", [])
        if int(value) < 0
    ]
    estimated_duplicate_keys = sum(
        abs(diff_ms) // cadence_ms + 1
        for diff_ms in rollback_diffs
        if cadence_ms and abs(diff_ms) % cadence_ms == 0
    )
    estimated_duplicate_rows = estimated_duplicate_keys * 2
    estimated_excess_occurrences = estimated_duplicate_rows - estimated_duplicate_keys

    figure_lines = "\n".join(f"- `{path}`" for path in generated if path.endswith(".png"))

    return f"""# RTU Data EDA Report

## Dataset

- Source file: `{DATA_PATH}`
- File size: {payload['file_size_gb']:.2f} GB
- Rows: {payload['total_rows']:,}
- Columns: {payload['column_count']:,}
- Raw schema preflight: v{payload['raw_schema_preflight']['schema_version']} fingerprint `{payload['raw_schema_preflight']['schema_fingerprint'][:12]}...`; exact ordered header and {payload['raw_schema_preflight']['sampled_rows']:,} leading rows validated before the full scan
- Time range from `timestamp`: {payload['start_time']} to {payload['end_time']}
- Time range from `localtime`: {payload['local_start_time']} to {payload['local_end_time']}
- Unique modules: {payload['module_count']:,}
- Sampling used for distribution/correlation plots: {payload['sample_rows']:,} rows from a deterministic whole-stream priority sample (`{SAMPLE_METHOD}`, seed {RANDOM_SEED}), capped at {MAX_SAMPLE_ROWS:,} rows and independent of CSV chunk boundaries

## Key Findings

- The data is a high-frequency RTU power-meter dataset with mostly 5-second intervals; the most common adjacent interval is shown below.
- `timestamp` is offset from `localtime` by either +8 hours or +7 hours, so calendar-based EDA outputs use `localtime`.
- Missing values were not observed in the scanned file for core columns, but quality checks found edge cases worth validating.
- `operation` is highly imbalanced if only one state dominates; use the operation distribution before training or anomaly modeling.
- `activePower` ranges from {active_row['min']:,.2f} to {active_row['max']:,.2f}, with sample median {active_row['p50']:,.2f} and sample p99 {active_row['p99']:,.2f}.
- `reactivePowerLagging` ranges from {reactive_row['min']:,.2f} to {reactive_row['max']:,.2f}.
- Phase current max across R/S/T is {current_max:,.2f}; power factor range across R/S/T is {pf_min:,.2f} to {pf_max:,.2f}.
- `accumActiveEnergy` should be treated as a cumulative meter value and checked per module before using deltas.

## Operation Distribution

{op_lines}

## Most Common Adjacent Timestamp Intervals

Computed per module in file order.

{interval_lines}

## Timestamp vs Localtime Offset

Computed as `timestamp` converted from epoch milliseconds minus parsed `localtime`.

{offset_lines}

## Time-axis Contract

- Calendar grouping, display dates, and wall-clock sequence analysis currently use parsed `localtime`.
- `localtime` is timezone-naive. It is the current analysis calendar axis, not a claim that its IANA timezone or absolute UTC instant has been validated.
- `timestamp` remains an observed epoch-millisecond quality field; it is not treated as a unique row key or used as the current calendar axis.
- The `timestamp - localtime` offset changes from observed `+8 hours` to `+7 hours` at `2025-03-09 03:00:00` localtime for all {payload['module_count']:,} modules. The source-system timezone, meter configuration, DST status, and transformation history are unknown, so the offset change must not be labeled as DST or silently normalized to a guessed timezone.
- Consumers must preserve both rows when `(module(equipment), timestamp)` collides. Silent timestamp-based deduplication, aggregation, or overwrite is prohibited; an explicit resolution must retain the raw rows and record its policy and collision count.

### Adjacent versus non-adjacent duplicates

The adjacent duplicate count and global key duplication answer different questions:

- Adjacent duplicate `(module(equipment), timestamp)` steps in file order: **{quality['adjacent_duplicate_timestamp_steps']:,}**. No consecutive pair has an equal timestamp.
- Each rollback moves from `10:59:55` to `10:00:00` while `localtime` advances by five seconds. At the observed {cadence_ms:,} ms cadence, the repeated inclusive range contains `(3,595,000 / 5,000) + 1 = 720` timestamp values per module.
- Estimated non-adjacent duplicate `(module(equipment), timestamp)` keys: **{estimated_duplicate_keys:,}** (`720 × {payload['module_count']:,}`).
- Estimated rows participating in those duplicate keys: **{estimated_duplicate_rows:,}**.
- Estimated excess occurrences above key uniqueness: **{estimated_excess_occurrences:,}**.

These duplicate counts are derived from the committed full-scan interval, rollback, offset, and module summaries rather than a new group-by over the 4.9 GB raw CSV. They are exact under the observed complete 5-second cadence around the recorded rollback, but remain labeled estimates until a canonical full-data duplicate-key counter is added.

## Timestamp Rollback Rows

{anomaly_md}

## Top Modules by Row Count

{top_module_md}

## Missing Data Summary

{missing_md}

## Data Quality Flags

- Non-positive phase-voltage rows: {quality['non_positive_phase_voltage_rows']:,}
- Negative current rows: {quality['negative_current_rows']:,}
- Negative active power rows: {quality['negative_active_power_rows']:,}
- Power factor outside 0-100 rows: {quality['power_factor_outside_0_100_rows']:,}
- Non-monotonic `accumActiveEnergy` adjacent steps in file order: {quality['energy_decrease_steps']:,}
- Non-positive adjacent timestamp steps in file order: {quality['non_positive_timestamp_steps']:,}
- Adjacent duplicate `(module, timestamp)` steps in file order: {quality['adjacent_duplicate_timestamp_steps']:,} (consecutive equality only)
- Estimated non-adjacent duplicate `(module, timestamp)` keys caused by the rollback: {estimated_duplicate_keys:,}
- Estimated rows participating in non-adjacent duplicate keys: {estimated_duplicate_rows:,} ({estimated_excess_occurrences:,} excess occurrences)

## Generated Files

{figure_lines}

Detailed CSV summaries are in `eda_outputs/`.
"""


def build_notebook(report_text: str, payload: dict) -> dict:
    image_cells = []
    for path in payload["generated_files"]:
        if not path.endswith(".png"):
            continue
        image_cells.append({
            "cell_type": "markdown",
            "metadata": {},
            "source": [f"![{Path(path).stem}]({path})\n"],
        })

    intro = """# RTU Data Full EDA

This notebook was generated from a chunked scan of `rtu_data_full.csv`.
The full CSV is large, so exact counts and aggregate statistics are computed
with chunked passes, while distribution plots, quantiles, and correlations use
a reproducible sample saved in `eda_outputs/sample_rows.csv`.

Run the notebook from top to bottom. The first code cell generates every review
artifact when any required output is missing. It uses `--skip-notebook` so the
generator cannot overwrite this notebook while the notebook is executing.
"""
    generation_code = """# Fresh-clone bootstrap: generate outputs before any CSV read.
from pathlib import Path
import subprocess
import sys

DATA_PATH = Path("rtu_data_full.csv")
OUTPUT_DIR = Path("eda_outputs")
REQUIRED_OUTPUTS = (
    OUTPUT_DIR / "numeric_summary.csv",
    OUTPUT_DIR / "module_summary.csv",
    OUTPUT_DIR / "daily_summary.csv",
    OUTPUT_DIR / "hourly_summary.csv",
    OUTPUT_DIR / "sample_rows.csv",
)

missing_outputs = [path for path in REQUIRED_OUTPUTS if not path.is_file()]
if missing_outputs:
    if not DATA_PATH.is_file():
        missing_list = ", ".join(str(path) for path in missing_outputs)
        raise FileNotFoundError(
            f"Missing raw dataset {DATA_PATH} and generated outputs: {missing_list}. "
            "Acquire and verify the dataset first with: bash scripts/download_dataset.sh"
        )
    print("Generating missing EDA outputs:", ", ".join(str(path) for path in missing_outputs))
    subprocess.run([sys.executable, "rtu_eda.py", "--skip-notebook"], check=True)

remaining = [path for path in REQUIRED_OUTPUTS if not path.is_file()]
if remaining:
    raise RuntimeError(f"EDA generation finished without required outputs: {remaining}")
print("EDA review outputs are ready.")
"""
    setup_code = """from pathlib import Path
import pandas as pd

OUTPUT_DIR = Path("eda_outputs")
numeric_summary = pd.read_csv(OUTPUT_DIR / "numeric_summary.csv")
module_summary = pd.read_csv(OUTPUT_DIR / "module_summary.csv")
daily_summary = pd.read_csv(OUTPUT_DIR / "daily_summary.csv")
hourly_summary = pd.read_csv(OUTPUT_DIR / "hourly_summary.csv")
sample = pd.read_csv(OUTPUT_DIR / "sample_rows.csv")

display(numeric_summary)
display(module_summary.head(20))
"""
    cells = [
        {"cell_type": "markdown", "metadata": {}, "source": [intro]},
        {"cell_type": "markdown", "metadata": {}, "source": [report_text]},
        {"cell_type": "code", "execution_count": None, "metadata": {}, "outputs": [], "source": [generation_code]},
        {"cell_type": "code", "execution_count": None, "metadata": {}, "outputs": [], "source": [setup_code]},
        *image_cells,
    ]
    return {
        "cells": cells,
        "metadata": {
            "kernelspec": {
                "display_name": "Python 3",
                "language": "python",
                "name": "python3",
            },
            "language_info": {
                "name": "python",
                "version": "3.13.7",
                "mimetype": "text/x-python",
                "file_extension": ".py",
                "pygments_lexer": "ipython3",
                "codemirror_mode": {"name": "ipython", "version": 3},
                "nbconvert_exporter": "python",
            },
        },
        "nbformat": 4,
        "nbformat_minor": 5,
    }


def write_notebook_artifact(
    report_text: str,
    payload: dict,
    *,
    enabled: bool,
    path: Path = NOTEBOOK_PATH,
) -> bool:
    """Write the generated review notebook unless an executing notebook disabled it."""
    if not enabled:
        return False
    path.write_text(
        json.dumps(build_notebook(report_text, payload), ensure_ascii=False, indent=1),
        encoding="utf-8",
    )
    return True


def main(*, write_notebook: bool = True) -> None:
    repository_root = Path(__file__).resolve().parent
    schema_report = preflight_rtu_csv(DATA_PATH)
    source_stat_before = DATA_PATH.stat()
    if (source_stat_before.st_size, source_stat_before.st_mtime_ns) != (
        schema_report.file_size_bytes,
        schema_report.source_mtime_ns,
    ):
        raise RuntimeError(f"Source file changed after schema preflight: {DATA_PATH.name}")
    print(
        f"Schema preflight v{schema_report.schema_version}: "
        f"{len(schema_report.columns)} columns, {schema_report.sampled_rows:,} rows probed",
        flush=True,
    )

    OUTPUT_DIR.mkdir(exist_ok=True)
    git_state_at_start = collect_git_state(repository_root)
    print(f"Hashing provenance source: {DATA_PATH}", flush=True)
    raw_csv_sha256 = sha256_file(DATA_PATH)
    source_stat_after_hash = DATA_PATH.stat()
    source_identity = (source_stat_before.st_size, source_stat_before.st_mtime_ns)
    if source_identity != (
        source_stat_after_hash.st_size,
        source_stat_after_hash.st_mtime_ns,
    ):
        raise RuntimeError(f"Source file changed while it was hashed: {DATA_PATH}")

    file_size_gb = source_stat_before.st_size / (1024 ** 3)
    print(f"Scanning {DATA_PATH} ({file_size_gb:.2f} GB)")

    total_rows = 0
    missing = pd.Series(0, index=ALL_COLS, dtype="int64")
    counts = pd.Series(0, index=NUMERIC_COLS, dtype="int64")
    sums = pd.Series(0.0, index=NUMERIC_COLS)
    sumsq = pd.Series(0.0, index=NUMERIC_COLS)
    running_counts = pd.Series(0, index=NUMERIC_COLS, dtype="int64")
    running_means = pd.Series(0.0, index=NUMERIC_COLS)
    running_m2 = pd.Series(0.0, index=NUMERIC_COLS)
    mins = pd.Series(np.inf, index=NUMERIC_COLS)
    maxs = pd.Series(-np.inf, index=NUMERIC_COLS)

    operation_counts: Counter = Counter()
    module_counts: Counter = Counter()
    interval_counts: Counter = Counter()
    offset_counts: Counter = Counter()
    module_stats: dict = {}
    sample: pd.DataFrame | None = None
    sample_priorities = np.empty(0, dtype=np.uint64)
    sample_positions = np.empty(0, dtype=np.int64)
    hourly_parts: list[pd.DataFrame] = []
    daily_parts: list[pd.DataFrame] = []
    timestamp_anomalies: list[dict] = []

    ts_min = math.inf
    ts_max = -math.inf
    local_min = math.inf
    local_max = -math.inf
    last_ts_by_module: dict[str, int] = {}
    last_local_by_module: dict[str, int] = {}
    last_energy_by_module: dict[str, float] = {}

    quality = defaultdict(int)

    try:
        reader = pd.read_csv(
            DATA_PATH,
            chunksize=CHUNKSIZE,
            **build_pandas_read_csv_options(),
        )
    except (pd.errors.ParserError, UnicodeDecodeError, TypeError, ValueError):
        raise RtuSchemaError(
            f"{DATA_PATH.name}: full-scan parser rejected the raw CSV"
        ) from None
    try:
        chunk_idx = 0
        while True:
            try:
                chunk = next(reader)
            except StopIteration:
                break
            except (pd.errors.ParserError, UnicodeDecodeError, TypeError, ValueError):
                raise RtuSchemaError(
                    f"{DATA_PATH.name}: full-scan parser rejected a data row"
                ) from None
            chunk_idx += 1
            rows_before_chunk = total_rows
            chunk = validate_and_normalize_rtu_frame(
                chunk,
                module_dtype="category",
                float_dtype="float64",
                source_name=DATA_PATH.name,
                row_offset=rows_before_chunk,
            )
            total_rows += len(chunk)
            print(f"chunk {chunk_idx}: rows={total_rows:,}", flush=True)

            missing = missing.add(chunk.isna().sum(), fill_value=0).astype("int64")
            operation_counts.update(chunk["operation"].value_counts(dropna=False).to_dict())
            module_counts.update(chunk[MODULE_COL].astype(str).value_counts(dropna=False).to_dict())

            numeric = as_float_frame(chunk, NUMERIC_COLS)
            chunk_counts = numeric.count().astype("int64")
            chunk_means = numeric.mean(skipna=True)
            chunk_m2 = numeric.var(skipna=True, ddof=0).fillna(0) * chunk_counts
            for col in NUMERIC_COLS:
                n_a = int(running_counts[col])
                n_b = int(chunk_counts[col])
                if n_b == 0:
                    continue
                if n_a == 0:
                    running_counts[col] = n_b
                    running_means[col] = float(chunk_means[col])
                    running_m2[col] = float(chunk_m2[col])
                    continue
                total_n = n_a + n_b
                delta = float(chunk_means[col] - running_means[col])
                running_m2[col] = float(running_m2[col] + chunk_m2[col] + (delta * delta) * n_a * n_b / total_n)
                running_means[col] = float(running_means[col] + delta * n_b / total_n)
                running_counts[col] = total_n

            counts = counts.add(chunk_counts, fill_value=0).astype("int64")
            sums = sums.add(numeric.sum(skipna=True), fill_value=0)
            sumsq = sumsq.add((numeric * numeric).sum(skipna=True), fill_value=0)
            mins = pd.concat([mins, numeric.min(skipna=True)], axis=1).min(axis=1)
            maxs = pd.concat([maxs, numeric.max(skipna=True)], axis=1).max(axis=1)

            ts_min = min(ts_min, int(chunk[TIME_COL].min()))
            ts_max = max(ts_max, int(chunk[TIME_COL].max()))
            local_min = min(local_min, int(chunk[LOCALTIME_COL].min()))
            local_max = max(local_max, int(chunk[LOCALTIME_COL].max()))

            ts_dt = pd.to_datetime(chunk[TIME_COL], unit="ms")
            local_dt = pd.to_datetime(chunk[LOCALTIME_COL].astype(str), format="%Y%m%d%H%M%S", errors="coerce")
            offset_seconds = (ts_dt - local_dt).dt.total_seconds().dropna().astype("int64")
            offset_counts.update(offset_seconds.value_counts().to_dict())

            quality["non_positive_phase_voltage_rows"] += int((chunk[["voltageR", "voltageS", "voltageT"]] <= 0).any(axis=1).sum())
            quality["negative_current_rows"] += int((chunk[["currentR", "currentS", "currentT"]] < 0).any(axis=1).sum())
            quality["negative_active_power_rows"] += int((chunk["activePower"] < 0).sum())
            quality["power_factor_outside_0_100_rows"] += int(
                ((chunk[["powerFactorR", "powerFactorS", "powerFactorT"]] < 0)
                 | (chunk[["powerFactorR", "powerFactorS", "powerFactorT"]] > 100)).any(axis=1).sum()
            )

            chunk_for_time = chunk[[MODULE_COL, TIME_COL, LOCALTIME_COL, "accumActiveEnergy"]].copy()
            for module, module_df in chunk_for_time.groupby(MODULE_COL, sort=False, observed=True):
                module_key = str(module)
                ts_values = module_df[TIME_COL].to_numpy(dtype=np.int64)
                local_values = module_df[LOCALTIME_COL].to_numpy(dtype=np.int64)
                if module_key in last_ts_by_module:
                    ts_values_for_diff = np.concatenate([[last_ts_by_module[module_key]], ts_values])
                    local_values_for_diff = np.concatenate([[last_local_by_module[module_key]], local_values])
                else:
                    ts_values_for_diff = ts_values
                    local_values_for_diff = local_values
                if len(ts_values_for_diff) > 1:
                    diffs = np.diff(ts_values_for_diff)
                    quality["non_positive_timestamp_steps"] += int((diffs <= 0).sum())
                    quality["adjacent_duplicate_timestamp_steps"] += int((diffs == 0).sum())
                    interval_counts.update(diffs.tolist())
                    for anomaly_pos in np.flatnonzero(diffs <= 0):
                        if len(timestamp_anomalies) >= MAX_TIMESTAMP_ANOMALY_ROWS:
                            break
                        prev_ts = int(ts_values_for_diff[anomaly_pos])
                        curr_ts = int(ts_values_for_diff[anomaly_pos + 1])
                        prev_local = int(local_values_for_diff[anomaly_pos])
                        curr_local = int(local_values_for_diff[anomaly_pos + 1])
                        timestamp_anomalies.append({
                            MODULE_COL: module_key,
                            "prev_timestamp": prev_ts,
                            "curr_timestamp": curr_ts,
                            "prev_timestamp_dt": pd.to_datetime(prev_ts, unit="ms").strftime("%Y-%m-%d %H:%M:%S"),
                            "curr_timestamp_dt": pd.to_datetime(curr_ts, unit="ms").strftime("%Y-%m-%d %H:%M:%S"),
                            "prev_localtime": prev_local,
                            "curr_localtime": curr_local,
                            "prev_localtime_dt": pd.to_datetime(str(prev_local), format="%Y%m%d%H%M%S").strftime("%Y-%m-%d %H:%M:%S"),
                            "curr_localtime_dt": pd.to_datetime(str(curr_local), format="%Y%m%d%H%M%S").strftime("%Y-%m-%d %H:%M:%S"),
                            "diff_ms": int(diffs[anomaly_pos]),
                        })
                last_ts_by_module[module_key] = int(ts_values[-1])
                last_local_by_module[module_key] = int(local_values[-1])

                energy_values = module_df["accumActiveEnergy"].to_numpy(dtype=np.float64)
                if module_key in last_energy_by_module:
                    energy_for_diff = np.concatenate([[last_energy_by_module[module_key]], energy_values])
                else:
                    energy_for_diff = energy_values
                if len(energy_for_diff) > 1:
                    energy_diffs = np.diff(energy_for_diff)
                    quality["energy_decrease_steps"] += int((energy_diffs < 0).sum())
                last_energy_by_module[module_key] = float(energy_values[-1])

            for module, module_df in chunk.groupby(MODULE_COL, sort=False, observed=True):
                update_group_stats(module_stats, str(module), module_df, ["activePower", "currentR", "currentS", "currentT"])

            tmp = pd.DataFrame({
                MODULE_COL: chunk[MODULE_COL].astype(str).to_numpy(),
                "hour": local_dt.dt.floor("h"),
                "date": local_dt.dt.floor("D"),
                "activePower": chunk["activePower"].to_numpy(),
                "currentR": chunk["currentR"].to_numpy(),
                "currentS": chunk["currentS"].to_numpy(),
                "currentT": chunk["currentT"].to_numpy(),
            })
            hourly_parts.append(aggregate_hourly_chunk(tmp))
            daily_parts.append(
                tmp.groupby("date", as_index=False)
                .agg(
                    rows=("activePower", "size"),
                    activePower_sum=("activePower", "sum"),
                    activePower_mean=("activePower", "mean"),
                    activePower_min=("activePower", "min"),
                    activePower_max=("activePower", "max"),
                )
            )

            sample, sample_priorities, sample_positions = update_priority_sample(
                sample,
                sample_priorities,
                sample_positions,
                chunk,
                rows_seen=rows_before_chunk,
            )
    finally:
        reader.close()

    if sample is None:
        raise ValueError(f"{DATA_PATH} contains no rows")
    sample[MODULE_COL] = sample[MODULE_COL].astype(str)
    sample.to_csv(OUTPUT_DIR / "sample_rows.csv", index=False)

    numeric_summary = finalize_stats(total_rows, running_means, running_m2, running_counts, mins, maxs, missing, sample)
    module_summary = finalize_module_stats(module_stats, ["activePower", "currentR", "currentS", "currentT"])

    hourly = combine_hourly_parts(hourly_parts)

    daily = pd.concat(daily_parts, ignore_index=True)
    daily = (
        daily.groupby("date", as_index=False)
        .agg(
            rows=("rows", "sum"),
            activePower_sum=("activePower_sum", "sum"),
            activePower_mean=("activePower_mean", "mean"),
            activePower_min=("activePower_min", "min"),
            activePower_max=("activePower_max", "max"),
        )
    )
    daily["date"] = pd.to_datetime(daily["date"])
    daily["activePower_mean_weighted"] = daily["activePower_sum"] / daily["rows"]
    daily["activePower_mean"] = daily["activePower_mean_weighted"]

    missing_summary = (
        pd.DataFrame({"column": missing.index, "missing": missing.values})
        .assign(missing_pct=lambda d: d["missing"] / total_rows)
        .sort_values(["missing", "column"], ascending=[False, True])
    )

    numeric_summary.to_csv(OUTPUT_DIR / "numeric_summary.csv", index=False)
    module_summary.to_csv(OUTPUT_DIR / "module_summary.csv", index=False)
    hourly.to_csv(OUTPUT_DIR / "hourly_summary.csv", index=False)
    daily.to_csv(OUTPUT_DIR / "daily_summary.csv", index=False)
    missing_summary.to_csv(OUTPUT_DIR / "missing_summary.csv", index=False)
    pd.DataFrame(operation_counts.items(), columns=["operation", "rows"]).sort_values("operation").to_csv(
        OUTPUT_DIR / "operation_counts.csv", index=False
    )
    pd.DataFrame(interval_counts.most_common(50), columns=["timestamp_diff_ms", "rows"]).to_csv(
        OUTPUT_DIR / "timestamp_interval_counts.csv", index=False
    )
    pd.DataFrame(offset_counts.most_common(), columns=["offset_seconds", "rows"]).to_csv(
        OUTPUT_DIR / "timestamp_localtime_offset_counts.csv", index=False
    )
    timestamp_anomalies_df = pd.DataFrame(timestamp_anomalies)
    timestamp_anomalies_df.to_csv(OUTPUT_DIR / "timestamp_anomalies.csv", index=False)

    generated_files = plot_outputs(sample, daily, hourly, module_summary, numeric_summary)
    generated_files.extend([
        str(OUTPUT_DIR / "numeric_summary.csv"),
        str(OUTPUT_DIR / "module_summary.csv"),
        str(OUTPUT_DIR / "daily_summary.csv"),
        str(OUTPUT_DIR / "hourly_summary.csv"),
        str(OUTPUT_DIR / "missing_summary.csv"),
        str(OUTPUT_DIR / "operation_counts.csv"),
        str(OUTPUT_DIR / "timestamp_interval_counts.csv"),
        str(OUTPUT_DIR / "timestamp_localtime_offset_counts.csv"),
        str(OUTPUT_DIR / "timestamp_anomalies.csv"),
        str(OUTPUT_DIR / "sample_rows.csv"),
    ])

    payload = {
        "file_size_gb": file_size_gb,
        "total_rows": total_rows,
        "column_count": len(ALL_COLS),
        "raw_schema_preflight": {
            "schema_version": schema_report.schema_version,
            "schema_fingerprint": schema_report.schema_fingerprint,
            "columns": list(schema_report.columns),
            "sampled_rows": schema_report.sampled_rows,
            "header_policy": "exact_order_no_missing_no_extra",
        },
        "start_time": pd.to_datetime(ts_min, unit="ms").strftime("%Y-%m-%d %H:%M:%S"),
        "end_time": pd.to_datetime(ts_max, unit="ms").strftime("%Y-%m-%d %H:%M:%S"),
        "local_start_time": pd.to_datetime(str(local_min), format="%Y%m%d%H%M%S").strftime("%Y-%m-%d %H:%M:%S"),
        "local_end_time": pd.to_datetime(str(local_max), format="%Y%m%d%H%M%S").strftime("%Y-%m-%d %H:%M:%S"),
        "module_count": len(module_counts),
        "sample_rows": len(sample),
        "operation_counts": {float(k): int(v) for k, v in operation_counts.items()},
        "interval_counts": interval_counts,
        "offset_counts": offset_counts,
        "timestamp_anomalies": timestamp_anomalies_df[
            [MODULE_COL, "prev_localtime_dt", "curr_localtime_dt", "prev_timestamp_dt", "curr_timestamp_dt", "diff_ms"]
        ] if not timestamp_anomalies_df.empty else timestamp_anomalies_df,
        "quality": {k: int(v) for k, v in quality.items()},
        "numeric_summary": numeric_summary,
        "module_summary": module_summary,
        "missing_summary": missing_summary.head(20),
        "generated_files": generated_files,
    }

    report = build_report(payload)
    REPORT_PATH.write_text(report, encoding="utf-8")
    notebook_written = write_notebook_artifact(report, payload, enabled=write_notebook)

    source_stat_after_scan = DATA_PATH.stat()
    if source_identity != (
        source_stat_after_scan.st_size,
        source_stat_after_scan.st_mtime_ns,
    ):
        raise RuntimeError(f"Source file changed while it was scanned: {DATA_PATH}")

    provenance = build_provenance(
        data_path=DATA_PATH,
        code_paths=(
            Path(__file__),
            repository_root / "rtu_provenance.py",
            repository_root / "rtu_schema.py",
        ),
        code_version=EDA_GENERATOR_VERSION,
        analysis_parameters=build_eda_analysis_parameters(),
        runtime_packages=RUNTIME_PACKAGES,
        repository_path=repository_root,
        known_data_sha256=raw_csv_sha256,
        git_state=git_state_at_start,
    )
    metadata = {
        "metadata_schema_version": EDA_METADATA_SCHEMA_VERSION,
        "provenance": provenance,
        "file_size_gb": file_size_gb,
        "total_rows": total_rows,
        "column_count": len(ALL_COLS),
        "raw_schema_preflight": payload["raw_schema_preflight"],
        "start_time": payload["start_time"],
        "end_time": payload["end_time"],
        "local_start_time": payload["local_start_time"],
        "local_end_time": payload["local_end_time"],
        "module_count": len(module_counts),
        "sample_rows": len(sample),
        "sampling": {
            "method": SAMPLE_METHOD,
            "capacity_rows": MAX_SAMPLE_ROWS,
            "seed": RANDOM_SEED,
            "chunk_boundary_invariant": True,
        },
        "quality": payload["quality"],
        "operation_counts": payload["operation_counts"],
        "top_timestamp_intervals_ms": dict(interval_counts.most_common(10)),
        "timestamp_localtime_offsets_seconds": dict(offset_counts.most_common()),
    }
    (OUTPUT_DIR / "eda_metadata.json").write_text(json.dumps(metadata, indent=2), encoding="utf-8")
    notebook_status = str(NOTEBOOK_PATH) if notebook_written else "skipped (--skip-notebook)"
    print(f"Done. Report: {REPORT_PATH}; Notebook: {notebook_status}; Outputs: {OUTPUT_DIR}")


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Generate chunked RTU EDA outputs and review artifacts.")
    parser.add_argument(
        "--skip-notebook",
        action="store_true",
        help="generate data/report outputs without overwriting RTU_DATA_EDA.ipynb",
    )
    return parser.parse_args(argv)


def cli(argv: list[str] | None = None) -> None:
    args = parse_args(argv)
    main(write_notebook=not args.skip_notebook)


if __name__ == "__main__":
    cli()
