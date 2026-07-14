"""Reusable correctness helpers for the detailed RTU analysis.

It provides small seams shared by the Notebook and ``rtu_efficiency_scan``
CLI: schema-safe anomaly batches, an atomic streaming CSV
sink, and chunk-boundary-safe integration of active-power observations. The
integration API itself performs no file I/O.
"""

from __future__ import annotations

import os
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable, Mapping

import numpy as np
import pandas as pd


MODULE_COL = "module(equipment)"
LOCALTIME_COL = "localtime"
POWER_COL = "activePower"

ANOMALY_COLUMNS: list[str] = [
    MODULE_COL,
    LOCALTIME_COL,
    "local_datetime",
    POWER_COL,
    "reactivePowerLagging",
    "voltageR",
    "voltageS",
    "voltageT",
    "currentR",
    "currentS",
    "currentT",
    "powerFactorR",
    "powerFactorS",
    "powerFactorT",
    "pf_mean_pct",
    "pf_vi_weighted_pct",
    "pf_pq_pct",
    "mean_phase_voltage",
    "low_pf_flag",
    "low_mean_voltage_flag",
    "severe_phase_voltage_flag",
]


ANOMALY_NUMERIC_COLUMNS: list[str] = [
    POWER_COL,
    "reactivePowerLagging",
    "voltageR",
    "voltageS",
    "voltageT",
    "currentR",
    "currentS",
    "currentT",
    "powerFactorR",
    "powerFactorS",
    "powerFactorT",
    "pf_mean_pct",
    "pf_vi_weighted_pct",
    "pf_pq_pct",
    "mean_phase_voltage",
]
ANOMALY_FLAG_COLUMNS: list[str] = [
    "low_pf_flag",
    "low_mean_voltage_flag",
    "severe_phase_voltage_flag",
]
ANOMALY_DTYPES: dict[str, str] = {
    MODULE_COL: "string",
    LOCALTIME_COL: "Int64",
    "local_datetime": "datetime64[ns]",
    **{column: "float64" for column in ANOMALY_NUMERIC_COLUMNS},
    **{column: "boolean" for column in ANOMALY_FLAG_COLUMNS},
}
ANOMALY_CSV_SCHEMA_VERSION = 1


def empty_anomaly_frame() -> pd.DataFrame:
    """Return an empty anomaly frame with the canonical column dtypes."""

    return pd.DataFrame(
        {
            column: pd.Series(dtype=ANOMALY_DTYPES[column])
            for column in ANOMALY_COLUMNS
        }
    )


def _coerce_boolean(values: pd.Series, *, column: str) -> pd.Series:
    if pd.api.types.is_bool_dtype(values.dtype):
        return values.astype("boolean")

    normalized = values.astype("string").str.strip().str.lower()
    mapped = normalized.map(
        {
            "true": True,
            "false": False,
            "1": True,
            "0": False,
        }
    )
    invalid = values.notna() & mapped.isna()
    if invalid.any():
        raise ValueError(f"anomaly column {column!r} contains invalid boolean values")
    return mapped.astype("boolean")


def normalize_anomaly_frame(frame: pd.DataFrame) -> pd.DataFrame:
    """Return a copy in canonical anomaly column order and dtypes.

    A completely empty frame may omit its columns. Non-empty frames must
    provide every public anomaly column. Extra columns are discarded.
    """

    if frame.empty:
        return empty_anomaly_frame()

    missing = [column for column in ANOMALY_COLUMNS if column not in frame.columns]
    if missing:
        raise ValueError(f"anomaly batch is missing columns: {missing}")

    normalized = frame.loc[:, ANOMALY_COLUMNS].copy()
    normalized[MODULE_COL] = normalized[MODULE_COL].astype("string")
    normalized[LOCALTIME_COL] = pd.to_numeric(
        normalized[LOCALTIME_COL],
        errors="coerce",
    ).astype("Int64")

    local_datetime = pd.to_datetime(
        normalized["local_datetime"],
        errors="coerce",
    )
    if isinstance(local_datetime.dtype, pd.DatetimeTZDtype):
        local_datetime = local_datetime.dt.tz_localize(None)
    normalized["local_datetime"] = local_datetime.astype("datetime64[ns]")

    for column in ANOMALY_NUMERIC_COLUMNS:
        normalized[column] = pd.to_numeric(
            normalized[column],
            errors="coerce",
        ).astype("float64")
    for column in ANOMALY_FLAG_COLUMNS:
        normalized[column] = _coerce_boolean(
            normalized[column],
            column=column,
        )
    return normalized.loc[:, ANOMALY_COLUMNS]


def combine_anomaly_parts(parts: Iterable[pd.DataFrame]) -> pd.DataFrame:
    """Combine anomaly batches with a stable schema and deterministic order.

    Empty batches are ignored. When every batch is empty, the returned frame
    still has exactly ANOMALY_COLUMNS, so callers can write a header-only CSV
    instead of failing on an empty pandas concatenation. Non-empty inputs may
    contain extra columns, which are intentionally omitted, but every declared
    anomaly column must be present.
    """

    selected_parts: list[pd.DataFrame] = []
    for part in parts:
        if part.empty:
            continue
        missing = [column for column in ANOMALY_COLUMNS if column not in part.columns]
        if missing:
            raise ValueError(f"anomaly batch is missing columns: {missing}")
        selected_parts.append(part.loc[:, ANOMALY_COLUMNS])

    if not selected_parts:
        return empty_anomaly_frame()

    combined = normalize_anomaly_frame(
        pd.concat(selected_parts, ignore_index=True)
    )
    return (
        combined
        .sort_values(
            [MODULE_COL, "local_datetime"],
            kind="mergesort",
            na_position="last",
        )
        .reset_index(drop=True)
        .loc[:, ANOMALY_COLUMNS]
    )


def read_anomaly_csv(
    path: str | Path,
    *,
    nrows: int | None = None,
) -> pd.DataFrame:
    """Read an anomaly CSV using the canonical schema, including zero rows."""

    if nrows is not None and nrows < 0:
        raise ValueError("nrows must be non-negative or None")
    return normalize_anomaly_frame(pd.read_csv(path, nrows=nrows))


@dataclass(frozen=True)
class AnomalyCsvSinkMetadata:
    """Non-sensitive progress metadata for one streaming anomaly export."""

    schema_version: int
    mode: str
    retention_policy: str
    max_rows: int | None
    matched_rows: int
    cached_rows: int
    dropped_rows: int
    truncated: bool
    peak_buffer_rows: int
    chunks_seen: int
    chunks_written: int

    def __post_init__(self) -> None:
        counters = (
            self.matched_rows,
            self.cached_rows,
            self.dropped_rows,
            self.peak_buffer_rows,
            self.chunks_seen,
            self.chunks_written,
        )
        if any(value < 0 for value in counters):
            raise ValueError("anomaly sink counters must be non-negative")
        if self.matched_rows != self.cached_rows + self.dropped_rows:
            raise ValueError("matched_rows must equal cached_rows plus dropped_rows")
        if self.chunks_written > self.chunks_seen:
            raise ValueError("chunks_written cannot exceed chunks_seen")
        if self.peak_buffer_rows > self.cached_rows:
            raise ValueError("peak_buffer_rows cannot exceed cached_rows")
        if self.truncated != (self.dropped_rows > 0):
            raise ValueError("truncated must reflect whether rows were dropped")
        if self.max_rows is not None:
            if (
                isinstance(self.max_rows, bool)
                or not isinstance(self.max_rows, int)
                or self.max_rows <= 0
            ):
                raise ValueError("max_rows must be a positive integer or None")
            if self.cached_rows > self.max_rows:
                raise ValueError("cached_rows cannot exceed max_rows")
            if self.peak_buffer_rows > self.max_rows:
                raise ValueError("peak_buffer_rows cannot exceed max_rows")

    @property
    def total_rows(self) -> int:
        """Compatibility alias for the number of rows retained in the cache."""

        return self.cached_rows

    def to_dict(self) -> dict[str, int | str | bool | None]:
        return {
            "schema_version": self.schema_version,
            "mode": self.mode,
            "retention_policy": self.retention_policy,
            "max_rows": self.max_rows,
            "matched_rows": self.matched_rows,
            "cached_rows": self.cached_rows,
            "dropped_rows": self.dropped_rows,
            "truncated": self.truncated,
            "peak_buffer_rows": self.peak_buffer_rows,
            "chunks_seen": self.chunks_seen,
            "chunks_written": self.chunks_written,
        }


class StreamingAnomalyCsvSink:
    """Retain anomaly rows in a private temporary CSV and promote atomically.

    With no limit, every input row is streamed. With max_rows, the sink applies
    a deterministic source-order-head policy: it counts every matched input
    row but normalizes and appends only the prefix needed to fill the cap. It
    never stores prior frames. The destination is unchanged until finalize
    succeeds. On a write, context, or finalization failure the partial
    temporary file is removed and any previous destination remains intact.
    """

    def __init__(
        self,
        destination: str | Path,
        max_rows: int | None = None,
    ) -> None:
        if max_rows is not None and (
            isinstance(max_rows, bool)
            or not isinstance(max_rows, int)
            or max_rows <= 0
        ):
            raise ValueError("max_rows must be a positive integer or None")

        self._destination = Path(destination)
        self._destination.parent.mkdir(parents=True, exist_ok=True)
        self._max_rows = max_rows
        self._state = "open"
        self._matched_rows = 0
        self._cached_rows = 0
        self._dropped_rows = 0
        self._peak_buffer_rows = 0
        self._chunks_seen = 0
        self._chunks_written = 0

        handle = tempfile.NamedTemporaryFile(
            mode="wb",
            prefix=f".{self._destination.name}.",
            suffix=".tmp",
            dir=self._destination.parent,
            delete=False,
        )
        self._temp_path = Path(handle.name)
        handle.close()
        try:
            empty_anomaly_frame().to_csv(self._temp_path, index=False)
        except BaseException:
            self._unlink_temp()
            self._state = "aborted"
            raise

    @property
    def metadata(self) -> AnomalyCsvSinkMetadata:
        return AnomalyCsvSinkMetadata(
            schema_version=ANOMALY_CSV_SCHEMA_VERSION,
            mode=(
                "bounded_streaming_csv"
                if self._max_rows is not None
                else "streaming_csv"
            ),
            retention_policy=(
                "source_order_head"
                if self._max_rows is not None
                else "all_rows"
            ),
            max_rows=self._max_rows,
            matched_rows=self._matched_rows,
            cached_rows=self._cached_rows,
            dropped_rows=self._dropped_rows,
            truncated=self._dropped_rows > 0,
            peak_buffer_rows=self._peak_buffer_rows,
            chunks_seen=self._chunks_seen,
            chunks_written=self._chunks_written,
        )

    @property
    def finalized(self) -> bool:
        return self._state == "finalized"

    def _ensure_open(self, action: str) -> None:
        if self._state != "open":
            raise RuntimeError(
                f"cannot {action} anomaly sink while state is {self._state}"
            )

    def _unlink_temp(self) -> None:
        try:
            self._temp_path.unlink(missing_ok=True)
        except (AttributeError, OSError):
            pass

    def _abort_after_failure(self) -> None:
        self._unlink_temp()
        self._state = "aborted"

    def write_chunk(self, frame: pd.DataFrame) -> None:
        """Count one input chunk and append only its retained source-order prefix."""

        self._ensure_open("write to")
        input_rows = len(frame)
        if self._max_rows is None:
            retained_rows = input_rows
        else:
            remaining = max(self._max_rows - self._cached_rows, 0)
            retained_rows = min(input_rows, remaining)

        try:
            if retained_rows:
                normalized = normalize_anomaly_frame(frame.iloc[:retained_rows])
                normalized.to_csv(
                    self._temp_path,
                    mode="a",
                    header=False,
                    index=False,
                    date_format="%Y-%m-%d %H:%M:%S.%f",
                )
        except BaseException:
            self._abort_after_failure()
            raise

        self._matched_rows += input_rows
        self._cached_rows += retained_rows
        self._dropped_rows += input_rows - retained_rows
        self._peak_buffer_rows = max(self._peak_buffer_rows, retained_rows)
        self._chunks_seen += 1
        if retained_rows:
            self._chunks_written += 1

    def finalize(self) -> AnomalyCsvSinkMetadata:
        """Fsync and atomically replace the destination with the completed CSV."""

        self._ensure_open("finalize")
        try:
            with self._temp_path.open("rb") as stream:
                os.fsync(stream.fileno())
            os.replace(self._temp_path, self._destination)
        except BaseException:
            self._abort_after_failure()
            raise
        self._state = "finalized"
        return self.metadata

    def abort(self) -> None:
        """Discard the partial file without changing the destination."""

        if self._state == "finalized":
            raise RuntimeError("cannot abort a finalized anomaly sink")
        if self._state == "aborted":
            return
        self._abort_after_failure()

    def __enter__(self) -> "StreamingAnomalyCsvSink":
        self._ensure_open("enter")
        return self

    def __exit__(
        self,
        exc_type: object,
        exc: object,
        traceback: object,
    ) -> bool:
        if exc_type is not None:
            self.abort()
            return False
        if self._state == "open":
            self.finalize()
        return False

    def __del__(self) -> None:
        if getattr(self, "_state", None) == "open":
            self._unlink_temp()


@dataclass(frozen=True)
class PreviousPowerPoint:
    """The last point observed for one module at a chunk boundary."""

    local_datetime: pd.Timestamp | None
    active_power: float | None


@dataclass(frozen=True)
class LocaltimePowerIntegrationState:
    """Explicit state for localtime-adjacent left-rectangle integration.

    The mappings are copied by update_localtime_power_integration; the function
    never mutates a supplied state or input frame.
    """

    integrated_power_native_hours_by_module: Mapping[str, float] = field(
        default_factory=dict
    )
    valid_interval_count_by_module: Mapping[str, int] = field(default_factory=dict)
    excluded_interval_count_by_module: Mapping[str, int] = field(default_factory=dict)
    previous_point_by_module: Mapping[str, PreviousPowerPoint] = field(
        default_factory=dict
    )

    @property
    def total_valid_intervals(self) -> int:
        return sum(self.valid_interval_count_by_module.values())

    @property
    def total_excluded_intervals(self) -> int:
        return sum(self.excluded_interval_count_by_module.values())

    @property
    def total_integrated_power_native_hours(self) -> float:
        return sum(self.integrated_power_native_hours_by_module.values())


def _parse_compact_localtime(values: pd.Series) -> pd.Series:
    """Parse the dataset's YYYYmmddHHMMSS local calendar representation."""

    if isinstance(values.dtype, pd.DatetimeTZDtype) or pd.api.types.is_datetime64_dtype(
        values.dtype
    ):
        return pd.to_datetime(values, errors="coerce")

    text = (
        values.astype("string")
        .str.strip()
        .str.replace(r"\.0$", "", regex=True)
    )
    return pd.to_datetime(
        text,
        format="%Y%m%d%H%M%S",
        errors="coerce",
    )


def update_localtime_power_integration(
    frame: pd.DataFrame,
    state: LocaltimePowerIntegrationState | None = None,
    *,
    expected_interval_seconds: int = 5,
    module_col: str = MODULE_COL,
    localtime_col: str = LOCALTIME_COL,
    power_col: str = POWER_COL,
) -> LocaltimePowerIntegrationState:
    """Return updated per-module left-rectangle integration state.

    Each current point closes the interval that began at the preceding point
    for the same module. The preceding active-power value is held constant
    across that interval (left rectangle). Therefore N cadence-valid points
    contribute exactly N - 1 intervals; a module's first point contributes no
    duration by itself.

    Only a strictly positive interval equal to expected_interval_seconds is
    accepted. Gaps, shorter cadences, invalid localtime values, non-increasing
    localtime, and intervals whose left power is invalid are excluded and
    counted. The source timestamp column is intentionally ignored: the
    repository contract declares parsed localtime as the current calendar and
    sequence axis.

    The returned state carries the last point for every module, so updating it
    with arbitrary consecutive chunks produces the same totals as one update
    with their concatenation. The function performs no I/O and does not mutate
    frame or state.
    """

    if expected_interval_seconds <= 0:
        raise ValueError("expected_interval_seconds must be positive")

    required = [module_col, localtime_col, power_col]
    missing = [column for column in required if column not in frame.columns]
    if missing:
        raise ValueError(f"integration frame is missing columns: {missing}")

    current_state = state or LocaltimePowerIntegrationState()
    totals = dict(current_state.integrated_power_native_hours_by_module)
    valid_counts = dict(current_state.valid_interval_count_by_module)
    excluded_counts = dict(current_state.excluded_interval_count_by_module)
    previous_points = dict(current_state.previous_point_by_module)

    if frame.empty:
        return LocaltimePowerIntegrationState(
            integrated_power_native_hours_by_module=totals,
            valid_interval_count_by_module=valid_counts,
            excluded_interval_count_by_module=excluded_counts,
            previous_point_by_module=previous_points,
        )

    expected_delta = pd.Timedelta(seconds=expected_interval_seconds)
    grouped = frame.groupby(
        module_col,
        sort=False,
        observed=True,
        dropna=False,
    )
    for module_value, group in grouped:
        module = str(module_value)
        localtimes = _parse_compact_localtime(group[localtime_col])
        powers = pd.to_numeric(group[power_col], errors="coerce").to_numpy(
            dtype="float64",
            na_value=np.nan,
        )
        time_values = localtimes.to_numpy(dtype="datetime64[ns]")

        previous = previous_points.get(module)
        if previous is not None:
            previous_time = (
                np.datetime64("NaT", "ns")
                if previous.local_datetime is None
                else previous.local_datetime.to_datetime64()
            )
            previous_power = (
                np.nan if previous.active_power is None else previous.active_power
            )
            time_values = np.concatenate(
                [np.asarray([previous_time], dtype="datetime64[ns]"), time_values]
            )
            powers = np.concatenate(
                [np.asarray([previous_power], dtype="float64"), powers]
            )

        totals.setdefault(module, 0.0)
        valid_counts.setdefault(module, 0)
        excluded_counts.setdefault(module, 0)

        candidate_count = max(len(time_values) - 1, 0)
        if candidate_count:
            deltas = pd.Series(time_values[1:]) - pd.Series(time_values[:-1])
            left_powers = powers[:-1]
            valid = deltas.eq(expected_delta).to_numpy() & np.isfinite(left_powers)
            valid_count = int(valid.sum())
            totals[module] += float(
                left_powers[valid].sum() * expected_interval_seconds / 3600
            )
            valid_counts[module] += valid_count
            excluded_counts[module] += candidate_count - valid_count

        last_time_value = time_values[-1]
        last_localtime = (
            None if np.isnat(last_time_value) else pd.Timestamp(last_time_value)
        )
        last_power_value = float(powers[-1])
        last_power = last_power_value if np.isfinite(last_power_value) else None
        previous_points[module] = PreviousPowerPoint(
            local_datetime=last_localtime,
            active_power=last_power,
        )

    return LocaltimePowerIntegrationState(
        integrated_power_native_hours_by_module=totals,
        valid_interval_count_by_module=valid_counts,
        excluded_interval_count_by_module=excluded_counts,
        previous_point_by_module=previous_points,
    )
