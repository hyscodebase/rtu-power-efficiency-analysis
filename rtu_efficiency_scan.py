"""Importable full-scan engine and CLI for detailed RTU analysis caches.

The module owns the raw CSV -> bounded row cache / 15-minute aggregate
boundary.  It deliberately has no Notebook, IPython, or plotting dependency.
All persisted CSVs are written through sibling temporary files and promoted
with ``os.replace``; the metadata file is the final commit marker.
"""

from __future__ import annotations

import argparse
import fcntl
import hashlib
import hmac
import json
import math
import os
import sys
import tempfile
import time
from collections import Counter
from collections.abc import Callable, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Literal

import numpy as np
import pandas as pd

from rtu_cache import build_cache_manifest, cache_files_are_current
from rtu_efficiency import (
    ANOMALY_COLUMNS,
    ANOMALY_CSV_SCHEMA_VERSION,
    LocaltimePowerIntegrationState,
    StreamingAnomalyCsvSink,
    read_anomaly_csv,
    update_localtime_power_integration,
)
from rtu_provenance import build_provenance, sha256_file
from rtu_schema import (
    ACCUMULATED_ENERGY_COLUMN,
    LOCALTIME_COLUMN,
    MODULE_COLUMN,
    OPERATION_COLUMN,
    RTU_COLUMNS,
    RTU_FLOAT_COLUMNS,
    TIMESTAMP_COLUMN,
    RtuSchemaError,
    RtuSchemaReport,
    build_pandas_parse_dtypes,
    build_pandas_read_csv_options,
    build_pandas_read_dtypes,
    preflight_rtu_csv,
    rtu_schema_contract,
    validate_and_normalize_rtu_frame,
)


CACHE_SCHEMA_VERSION = 9
CACHE_CODE_VERSION = "rtu-efficiency-scan-module-cli-v2"
DATASET_RELEASE_ZIP_SHA256 = (
    "0141f850d2bf5598dbeada91182da66a89729e051f5c869135fa85c87ba042d8"
)

MODULE_COL = MODULE_COLUMN
TIME_COL = TIMESTAMP_COLUMN
LOCALTIME_COL = LOCALTIME_COLUMN
OPERATION_COL = OPERATION_COLUMN
ENERGY_COL = ACCUMULATED_ENERGY_COLUMN
PHASE_VOLTAGES = ["voltageR", "voltageS", "voltageT"]
LINE_VOLTAGES = ["voltageRS", "voltageST", "voltageTR"]
PHASE_CURRENTS = ["currentR", "currentS", "currentT"]
PHASE_PF = ["powerFactorR", "powerFactorS", "powerFactorT"]
POWER_COL = "activePower"
REACTIVE_COL = "reactivePowerLagging"
REQUIRED_COLUMNS = list(RTU_COLUMNS)
FLOAT_COLUMNS = list(RTU_FLOAT_COLUMNS)
PARSE_DTYPES = build_pandas_parse_dtypes()
READ_DTYPES = build_pandas_read_dtypes(
    module_dtype="string",
    float_dtype="float32",
)

WINDOW_CACHE_NAME = "window_15min.csv"
SAMPLE_CACHE_NAME = "balanced_sample.csv"
ANOMALY_CACHE_NAME = "row_level_anomalies.csv"
TIMESTAMP_ANOMALY_CACHE_NAME = "timestamp_anomalies.csv"
METADATA_CACHE_NAME = "scan_metadata.json"
TIMESTAMP_ANOMALY_COLUMNS = [
    MODULE_COL,
    LOCALTIME_COL,
    "previous_timestamp",
    "timestamp",
    "diff_ms",
]
ARTIFACT_KEYS = ("window", "sample", "anomaly", "timestamp")


def _require_positive_int(name: str, value: int) -> None:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ValueError(f"{name} must be a positive integer")


@dataclass(frozen=True)
class ThresholdConfig:
    """Thresholds used for row flags and aggregate quality counters."""

    pf_low: float = 85.0
    mean_phase_voltage_low: float = 210.0
    any_phase_voltage_severe: float = 198.0
    current_unbalance_reference: float = 10.0
    line_voltage_unbalance_reference: float = 2.0

    def __post_init__(self) -> None:
        for name, value in self.__dict__.items():
            if isinstance(value, bool) or not math.isfinite(float(value)):
                raise ValueError(f"{name} must be finite")

    def to_dict(self) -> dict[str, float]:
        return {
            "pf_low": float(self.pf_low),
            "mean_phase_voltage_low": float(self.mean_phase_voltage_low),
            "any_phase_voltage_severe": float(self.any_phase_voltage_severe),
            "current_unbalance_reference": float(
                self.current_unbalance_reference
            ),
            "line_voltage_unbalance_reference": float(
                self.line_voltage_unbalance_reference
            ),
        }


@dataclass(frozen=True)
class ScanConfig:
    """Immutable semantic configuration for a detailed raw-data scan."""

    chunksize: int = 600_000
    sample_per_chunk: int = 2_500
    sample_per_module: int = 8_000
    anomaly_cache_max_rows: int = 100_000
    window_minutes: int = 15
    expected_interval_seconds: int = 5
    min_window_coverage: float = 0.80
    random_seed: int = 42
    thresholds: ThresholdConfig = field(default_factory=ThresholdConfig)

    def __post_init__(self) -> None:
        for name in (
            "chunksize",
            "sample_per_chunk",
            "sample_per_module",
            "anomaly_cache_max_rows",
            "window_minutes",
            "expected_interval_seconds",
        ):
            _require_positive_int(name, getattr(self, name))
        if isinstance(self.random_seed, bool) or not isinstance(self.random_seed, int):
            raise ValueError("random_seed must be an integer")
        if (
            isinstance(self.min_window_coverage, bool)
            or not math.isfinite(float(self.min_window_coverage))
            or not 0 <= float(self.min_window_coverage) <= 1
        ):
            raise ValueError("min_window_coverage must be between zero and one")
        if not isinstance(self.thresholds, ThresholdConfig):
            raise TypeError("thresholds must be a ThresholdConfig")


DEFAULT_SCAN_CONFIG = ScanConfig()


@dataclass(frozen=True)
class ScanPaths:
    """Input and output locations; paths never enter the cache fingerprint."""

    data_path: Path
    output_dir: Path

    def __post_init__(self) -> None:
        object.__setattr__(self, "data_path", Path(self.data_path))
        object.__setattr__(self, "output_dir", Path(self.output_dir))

    @property
    def window_cache_path(self) -> Path:
        return self.output_dir / WINDOW_CACHE_NAME

    @property
    def sample_cache_path(self) -> Path:
        return self.output_dir / SAMPLE_CACHE_NAME

    @property
    def anomaly_cache_path(self) -> Path:
        return self.output_dir / ANOMALY_CACHE_NAME

    @property
    def timestamp_anomaly_cache_path(self) -> Path:
        return self.output_dir / TIMESTAMP_ANOMALY_CACHE_NAME

    @property
    def metadata_cache_path(self) -> Path:
        return self.output_dir / METADATA_CACHE_NAME

    @property
    def lock_path(self) -> Path:
        return self.output_dir / ".scan.lock"

    @property
    def artifact_paths(self) -> dict[str, Path]:
        return {
            "window": self.window_cache_path,
            "sample": self.sample_cache_path,
            "anomaly": self.anomaly_cache_path,
            "timestamp": self.timestamp_anomaly_cache_path,
        }

    @property
    def required_cache_files(self) -> tuple[Path, ...]:
        return (*self.artifact_paths.values(), self.metadata_cache_path)

    @property
    def logical_cache_names(self) -> tuple[str, ...]:
        return (
            WINDOW_CACHE_NAME,
            SAMPLE_CACHE_NAME,
            ANOMALY_CACHE_NAME,
            TIMESTAMP_ANOMALY_CACHE_NAME,
            METADATA_CACHE_NAME,
        )


@dataclass(frozen=True)
class ScanResult:
    """Loaded detailed-scan tables plus their committed cache locations."""

    windows: pd.DataFrame
    valid_windows: pd.DataFrame
    sample: pd.DataFrame
    anomalies: pd.DataFrame
    timestamp_anomalies: pd.DataFrame
    metadata: dict[str, Any]
    data_source: Literal["scan", "cache"]
    artifact_paths: Mapping[str, Path]

    @property
    def window_cache_path(self) -> Path:
        return self.artifact_paths["window"]

    @property
    def sample_cache_path(self) -> Path:
        return self.artifact_paths["sample"]

    @property
    def anomaly_cache_path(self) -> Path:
        return self.artifact_paths["anomaly"]

    @property
    def timestamp_anomaly_cache_path(self) -> Path:
        return self.artifact_paths["timestamp"]

    @property
    def metadata_cache_path(self) -> Path:
        return self.artifact_paths["metadata"]


ProgressCallback = Callable[[str], None]


def _module_root() -> Path:
    return Path(__file__).resolve().parent


def _analysis_code_paths() -> tuple[Path, ...]:
    root = _module_root()
    return tuple(
        root / name
        for name in (
            "rtu_efficiency_scan.py",
            "rtu_efficiency.py",
            "rtu_cache.py",
            "rtu_provenance.py",
            "rtu_schema.py",
            "rtu_units.py",
        )
    )


def build_analysis_config(
    config: ScanConfig = DEFAULT_SCAN_CONFIG,
) -> dict[str, Any]:
    """Build the path-free, JSON-safe configuration bound to cache v9."""

    if not isinstance(config, ScanConfig):
        raise TypeError("config must be a ScanConfig")
    code_paths = _analysis_code_paths()
    raw_reader_options = build_pandas_read_csv_options()
    return {
        "chunksize": config.chunksize,
        "sample_per_chunk": config.sample_per_chunk,
        "sample_per_module": config.sample_per_module,
        "row_anomaly_cache": {
            "schema_version": ANOMALY_CSV_SCHEMA_VERSION,
            "mode": "bounded_streaming_csv",
            "retention_policy": "source_order_head",
            "max_rows": config.anomaly_cache_max_rows,
        },
        "window_minutes": config.window_minutes,
        "expected_interval_seconds": config.expected_interval_seconds,
        "power_integration": {
            "axis": "localtime",
            "method": "left_rectangle",
            "cadence_policy": "exact_only",
        },
        "min_window_coverage": config.min_window_coverage,
        "random_seed": config.random_seed,
        "thresholds": config.thresholds.to_dict(),
        "required_columns": list(REQUIRED_COLUMNS),
        "parse_dtypes": dict(PARSE_DTYPES),
        "raw_reader_options": {
            key: value for key, value in raw_reader_options.items() if key != "dtype"
        },
        "read_dtypes": dict(READ_DTYPES),
        "raw_schema": rtu_schema_contract(),
        "analysis_code_sha256": {
            path.name: sha256_file(path) for path in code_paths
        },
        "runtime_versions": {
            "python": (
                f"{sys.version_info.major}.{sys.version_info.minor}."
                f"{sys.version_info.micro}"
            ),
            "numpy": np.__version__,
            "pandas": pd.__version__,
        },
    }


def expected_cache_manifest(
    paths: ScanPaths,
    config: ScanConfig = DEFAULT_SCAN_CONFIG,
) -> dict[str, Any]:
    """Return the deterministic expected manifest without absolute paths."""

    if not isinstance(paths, ScanPaths):
        raise TypeError("paths must be a ScanPaths")
    stat_before = paths.data_path.stat()
    manifest = build_cache_manifest(
        data_path=paths.data_path,
        analysis_config=build_analysis_config(config),
        required_cache_files=paths.logical_cache_names,
        cache_schema_version=CACHE_SCHEMA_VERSION,
        cache_code_version=CACHE_CODE_VERSION,
        documented_source_sha256=DATASET_RELEASE_ZIP_SHA256,
    )
    stat_after = paths.data_path.stat()
    if _stat_identity(stat_before) != _stat_identity(stat_after):
        raise RuntimeError(
            f"source file changed while its manifest was built: {paths.data_path.name}"
        )
    return manifest


def add_row_features(
    frame: pd.DataFrame,
    config: ScanConfig = DEFAULT_SCAN_CONFIG,
) -> pd.DataFrame:
    """Add the detailed Notebook's row-level electrical diagnostics."""

    thresholds = config.thresholds
    out = frame.copy()
    phase_v = out[PHASE_VOLTAGES].astype("float64")
    line_v = out[LINE_VOLTAGES].astype("float64")
    phase_i = out[PHASE_CURRENTS].astype("float64")
    phase_pf = out[PHASE_PF].astype("float64")

    mean_phase_v = phase_v.mean(axis=1)
    mean_line_v = line_v.mean(axis=1)
    mean_i = phase_i.mean(axis=1)
    vi = phase_v.to_numpy() * phase_i.to_numpy()
    vi_sum = vi.sum(axis=1)
    pq_magnitude = np.hypot(out[POWER_COL], out[REACTIVE_COL])

    out["local_datetime"] = pd.to_datetime(
        out[LOCALTIME_COL].astype("int64").astype(str),
        format="%Y%m%d%H%M%S",
        errors="coerce",
    )
    out["mean_phase_voltage"] = mean_phase_v
    out["mean_line_voltage"] = mean_line_v
    out["mean_current"] = mean_i
    out["pf_mean_pct"] = phase_pf.mean(axis=1)
    out["pf_vi_weighted_pct"] = np.divide(
        (vi * phase_pf.to_numpy()).sum(axis=1),
        vi_sum,
        out=np.full(len(out), np.nan),
        where=vi_sum > 0,
    )
    out["pf_pq_pct"] = 100 * np.divide(
        out[POWER_COL],
        pq_magnitude,
        out=np.full(len(out), np.nan),
        where=pq_magnitude > 0,
    )
    out["pf_gap_pct_point"] = (
        out["pf_vi_weighted_pct"] - out["pf_pq_pct"]
    ).abs()
    out["reactive_ratio"] = np.divide(
        out[REACTIVE_COL],
        out[POWER_COL],
        out=np.full(len(out), np.nan),
        where=out[POWER_COL] > 0,
    )
    out["current_unbalance_pct"] = (
        phase_i.sub(mean_i, axis=0).abs().max(axis=1)
        .div(mean_i.where(mean_i > 0))
        * 100
    )
    out["line_voltage_unbalance_pct"] = (
        line_v.sub(mean_line_v, axis=0).abs().max(axis=1)
        .div(mean_line_v.where(mean_line_v > 0))
        * 100
    )
    out["i2_loss_proxy_pct"] = (
        phase_i.pow(2).sum(axis=1).div(3 * mean_i.pow(2)).sub(1) * 100
    )
    out["power_per_mean_amp"] = np.divide(
        out[POWER_COL],
        mean_i,
        out=np.full(len(out), np.nan),
        where=mean_i > 0,
    )
    mean_vi = vi.mean(axis=1)
    out["power_to_mean_vi_ratio"] = np.divide(
        out[POWER_COL],
        mean_vi,
        out=np.full(len(out), np.nan),
        where=mean_vi > 0,
    )
    out["low_pf_flag"] = out["pf_mean_pct"] < thresholds.pf_low
    out["low_mean_voltage_flag"] = (
        mean_phase_v < thresholds.mean_phase_voltage_low
    )
    out["severe_phase_voltage_flag"] = (
        phase_v.min(axis=1) < thresholds.any_phase_voltage_severe
    )
    return out


def _stat_identity(stat: os.stat_result) -> tuple[int, int]:
    return stat.st_size, stat.st_mtime_ns


def _ensure_source_unchanged(path: Path, initial: os.stat_result) -> None:
    current = path.stat()
    if _stat_identity(current) != _stat_identity(initial):
        raise RuntimeError(f"source file changed during scan: {path.name}")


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
        "bytes": size_bytes,
        "sha256": digest.hexdigest(),
        "rows": max(line_count - 1, 0),
    }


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
def _output_lock(paths: ScanPaths):
    paths.output_dir.mkdir(parents=True, exist_ok=True)
    with paths.lock_path.open("a+b") as stream:
        fcntl.flock(stream.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(stream.fileno(), fcntl.LOCK_UN)


def _artifact_matches(actual: Mapping[str, Any], expected: Any) -> bool:
    if not isinstance(expected, Mapping):
        return False
    try:
        return (
            expected["path"] == actual["path"]
            and type(expected["bytes"]) is int
            and expected["bytes"] == actual["bytes"]
            and type(expected["rows"]) is int
            and expected["rows"] == actual["rows"]
            and isinstance(expected["sha256"], str)
            and hmac.compare_digest(expected["sha256"], actual["sha256"])
        )
    except (KeyError, TypeError):
        return False


def _current_cache_metadata(
    paths: ScanPaths,
    manifest: Mapping[str, Any],
    *,
    force_rescan: bool,
) -> dict[str, Any] | None:
    if not cache_files_are_current(
        meta_path=paths.metadata_cache_path,
        required_cache_files=paths.required_cache_files,
        expected_manifest=manifest,
        force_rescan=force_rescan,
    ):
        return None
    try:
        metadata = json.loads(paths.metadata_cache_path.read_text(encoding="utf-8"))
        if not (
            metadata.get("cache_schema_version") == CACHE_SCHEMA_VERSION
            and metadata.get("cache_code_version") == CACHE_CODE_VERSION
            and metadata.get("cache_fingerprint")
            == manifest.get("cache_fingerprint")
            and metadata.get("cache_manifest") == dict(manifest)
        ):
            return None
        provenance = metadata["provenance"]
        expected_analysis_config = manifest["analysis_config"]
        provenance_files = provenance["generator"]["files"]
        provenance_code_hashes = {
            Path(record["path"]).name: record["sha256"]
            for record in provenance_files
        }
        if not (
            provenance["analysis_parameters"] == expected_analysis_config
            and provenance["generator"]["version"] == CACHE_CODE_VERSION
            and provenance_code_hashes
            == expected_analysis_config["analysis_code_sha256"]
            and provenance["source"]["file_name"]
            == manifest["raw_file_identity"]["name"]
            and provenance["source"]["size_bytes"]
            == manifest["raw_file_identity"]["size_bytes"]
            and provenance["source"]["sha256"]
            == manifest["raw_file_identity"]["sha256"]
        ):
            return None
        cache_artifacts = metadata["cache_artifacts"]
        if not isinstance(cache_artifacts, Mapping):
            return None
        actual_records: dict[str, dict[str, Any]] = {}
        for key in ARTIFACT_KEYS:
            actual_records[key] = _csv_artifact_record(paths.artifact_paths[key])
            if not _artifact_matches(actual_records[key], cache_artifacts.get(key)):
                return None

        anomaly_info = metadata["row_anomaly_cache"]
        anomaly_record = actual_records["anomaly"]
        if not (
            anomaly_info["matched_rows"]
            == anomaly_info["cached_rows"] + anomaly_info["dropped_rows"]
            and anomaly_info["cached_rows"] <= anomaly_info["max_rows"]
            and anomaly_info["truncated"] == (anomaly_info["dropped_rows"] > 0)
            and anomaly_info["cached_rows"] == anomaly_record["rows"]
            and anomaly_info["file_size_bytes"] == anomaly_record["bytes"]
            and hmac.compare_digest(
                anomaly_info["sha256"], anomaly_record["sha256"]
            )
            and metadata["sample_rows"] == actual_records["sample"]["rows"]
            and metadata["timestamp_anomaly_rows"]
            == actual_records["timestamp"]["rows"]
            and metadata["row_anomaly_rows"] == anomaly_info["matched_rows"]
            and metadata["rows"] == sum(metadata["module_counts"].values())
        ):
            return None
        return metadata
    except (
        KeyError,
        OSError,
        TypeError,
        ValueError,
        json.JSONDecodeError,
    ):
        return None


def _valid_windows(windows: pd.DataFrame, config: ScanConfig) -> pd.DataFrame:
    return (
        windows.loc[windows["coverage"] >= config.min_window_coverage]
        .copy()
        .sort_values([MODULE_COL, "window_start"])
        .reset_index(drop=True)
    )


def _result(
    *,
    windows: pd.DataFrame,
    sample: pd.DataFrame,
    anomalies: pd.DataFrame,
    timestamp_anomalies: pd.DataFrame,
    metadata: dict[str, Any],
    data_source: Literal["scan", "cache"],
    paths: ScanPaths,
    config: ScanConfig,
) -> ScanResult:
    return ScanResult(
        windows=windows,
        valid_windows=_valid_windows(windows, config),
        sample=sample,
        anomalies=anomalies,
        timestamp_anomalies=timestamp_anomalies,
        metadata=metadata,
        data_source=data_source,
        artifact_paths={
            **paths.artifact_paths,
            "metadata": paths.metadata_cache_path,
        },
    )


def _load_committed_result(
    paths: ScanPaths,
    config: ScanConfig,
    metadata: dict[str, Any],
) -> ScanResult:
    windows = pd.read_csv(paths.window_cache_path, parse_dates=["window_start"])
    sample = pd.read_csv(paths.sample_cache_path, parse_dates=["local_datetime"])
    anomalies = read_anomaly_csv(
        paths.anomaly_cache_path,
        nrows=metadata["row_anomaly_cache"]["cached_rows"],
    )
    timestamp_anomalies = pd.read_csv(paths.timestamp_anomaly_cache_path)
    return _result(
        windows=windows,
        sample=sample,
        anomalies=anomalies,
        timestamp_anomalies=timestamp_anomalies,
        metadata=metadata,
        data_source="cache",
        paths=paths,
        config=config,
    )


def _scan_raw_csv_unlocked(
    paths: ScanPaths,
    config: ScanConfig,
    cache_manifest: dict[str, Any],
    progress: ProgressCallback | None,
    source_stat: os.stat_result,
    schema_report: RtuSchemaReport,
) -> ScanResult:
    started = time.perf_counter()
    _ensure_source_unchanged(paths.data_path, source_stat)
    if source_stat.st_size != cache_manifest["raw_file_identity"]["size_bytes"]:
        raise RuntimeError("source size no longer matches the cache manifest")

    total_rows = 0
    missing = pd.Series(0, index=REQUIRED_COLUMNS, dtype="int64")
    module_counts: Counter[str] = Counter()
    operation_counts: Counter[str] = Counter()
    interval_counts: Counter[int] = Counter()
    quality: Counter[str] = Counter()
    window_parts: list[pd.DataFrame] = []
    sample_parts: list[pd.DataFrame] = []
    timestamp_anomalies: list[dict[str, Any]] = []

    last_timestamp: dict[str, int] = {}
    last_localtime: dict[str, int] = {}
    module_first_energy: dict[str, int] = {}
    module_last_energy: dict[str, int] = {}
    module_first_localtime: dict[str, int] = {}
    module_last_localtime: dict[str, int] = {}
    integration_state = LocaltimePowerIntegrationState()
    thresholds = config.thresholds

    anomaly_sink = StreamingAnomalyCsvSink(
        paths.anomaly_cache_path,
        max_rows=config.anomaly_cache_max_rows,
    )
    reader = None
    try:
        try:
            reader = pd.read_csv(
                paths.data_path,
                chunksize=config.chunksize,
                **build_pandas_read_csv_options(),
            )
        except (pd.errors.ParserError, UnicodeDecodeError, TypeError, ValueError):
            raise RtuSchemaError(
                f"{paths.data_path.name}: full-scan parser rejected the raw CSV"
            ) from None
        chunk_number = 0
        while True:
            try:
                raw = next(reader)
            except StopIteration:
                break
            except (pd.errors.ParserError, UnicodeDecodeError, TypeError, ValueError):
                raise RtuSchemaError(
                    f"{paths.data_path.name}: full-scan parser rejected a data row"
                ) from None
            chunk_number += 1
            raw = validate_and_normalize_rtu_frame(
                raw,
                module_dtype="string",
                float_dtype="float32",
                source_name=paths.data_path.name,
                row_offset=total_rows,
            )
            total_rows += len(raw)
            missing = missing.add(raw.isna().sum(), fill_value=0).astype("int64")
            chunk_module_counts = raw[MODULE_COL].value_counts(dropna=False)
            module_counts.update(
                {str(key): int(value) for key, value in chunk_module_counts.items()}
            )
            operation_counts.update(
                {
                    str(key): int(value)
                    for key, value in raw[OPERATION_COL].value_counts().items()
                }
            )
            integration_state = update_localtime_power_integration(
                raw,
                integration_state,
                expected_interval_seconds=config.expected_interval_seconds,
                module_col=MODULE_COL,
                localtime_col=LOCALTIME_COL,
                power_col=POWER_COL,
            )

            grouped = raw.groupby(MODULE_COL, sort=False, observed=True)
            previous_timestamp = grouped[TIME_COL].shift()
            previous_localtime = grouped[LOCALTIME_COL].shift()
            first_in_chunk = previous_timestamp.isna()
            if first_in_chunk.any():
                first_modules = raw.loc[first_in_chunk, MODULE_COL].astype(str)
                previous_timestamp.loc[first_in_chunk] = first_modules.map(
                    last_timestamp
                ).to_numpy()
                previous_localtime.loc[first_in_chunk] = first_modules.map(
                    last_localtime
                ).to_numpy()

            timestamp_diff = raw[TIME_COL].astype("float64") - previous_timestamp
            localtime_order_diff = (
                raw[LOCALTIME_COL].astype("float64") - previous_localtime
            )
            interval_counts.update(
                {
                    int(key): int(value)
                    for key, value in (
                        timestamp_diff.dropna()
                        .astype("int64")
                        .value_counts()
                        .items()
                    )
                }
            )
            quality["timestamp_non_increasing_steps"] += int(
                (timestamp_diff <= 0).sum()
            )
            quality["timestamp_adjacent_duplicates"] += int(
                (timestamp_diff == 0).sum()
            )
            quality["localtime_non_increasing_steps"] += int(
                (localtime_order_diff <= 0).sum()
            )

            bad_time_index = raw.index[
                (timestamp_diff <= 0) & previous_timestamp.notna()
            ]
            for index in bad_time_index:
                timestamp_anomalies.append(
                    {
                        MODULE_COL: str(raw.at[index, MODULE_COL]),
                        LOCALTIME_COL: int(raw.at[index, LOCALTIME_COL]),
                        "previous_timestamp": int(previous_timestamp.at[index]),
                        "timestamp": int(raw.at[index, TIME_COL]),
                        "diff_ms": int(timestamp_diff.at[index]),
                    }
                )

            quality["non_positive_phase_voltage_rows"] += int(
                (raw[PHASE_VOLTAGES] <= 0).any(axis=1).sum()
            )
            quality["negative_current_rows"] += int(
                (raw[PHASE_CURRENTS] < 0).any(axis=1).sum()
            )
            quality["non_positive_active_power_rows"] += int(
                (raw[POWER_COL] <= 0).sum()
            )
            quality["power_factor_outside_0_100_rows"] += int(
                ((raw[PHASE_PF] < 0) | (raw[PHASE_PF] > 100)).any(axis=1).sum()
            )

            enriched = add_row_features(raw, config)
            quality["low_pf_rows"] += int(enriched["low_pf_flag"].sum())
            quality["low_mean_voltage_rows"] += int(
                enriched["low_mean_voltage_flag"].sum()
            )
            quality["severe_phase_voltage_rows"] += int(
                enriched["severe_phase_voltage_flag"].sum()
            )
            quality["current_unbalance_gt_reference_rows"] += int(
                (
                    enriched["current_unbalance_pct"]
                    > thresholds.current_unbalance_reference
                ).sum()
            )
            quality["line_voltage_unbalance_gt_reference_rows"] += int(
                (
                    enriched["line_voltage_unbalance_pct"]
                    > thresholds.line_voltage_unbalance_reference
                ).sum()
            )
            quality["pf_gap_gt_5pp_rows"] += int(
                (enriched["pf_gap_pct_point"] > 5).sum()
            )

            local_code = raw[LOCALTIME_COL].astype("int64")
            hour_code = local_code // 10_000
            minute = (local_code // 100) % 100
            bucket_code = (
                hour_code * 100
                + (minute // config.window_minutes) * config.window_minutes
            )
            window_frame = pd.DataFrame(
                {
                    MODULE_COL: raw[MODULE_COL],
                    "bucket_code": bucket_code,
                    "active_power": enriched[POWER_COL].astype("float64"),
                    "active_power_sq": enriched[POWER_COL]
                    .astype("float64")
                    .pow(2),
                    "reactive_power": enriched[REACTIVE_COL].astype("float64"),
                    "pf_vi_weighted": enriched["pf_vi_weighted_pct"],
                    "pf_pq": enriched["pf_pq_pct"],
                    "pf_gap": enriched["pf_gap_pct_point"],
                    "mean_phase_voltage": enriched["mean_phase_voltage"],
                    "current_unbalance": enriched["current_unbalance_pct"],
                    "line_voltage_unbalance": enriched[
                        "line_voltage_unbalance_pct"
                    ],
                    "i2_loss_proxy": enriched["i2_loss_proxy_pct"],
                    "power_per_mean_amp": enriched["power_per_mean_amp"],
                    "power_to_mean_vi_ratio": enriched[
                        "power_to_mean_vi_ratio"
                    ],
                    "reactive_ratio": enriched["reactive_ratio"],
                    "low_pf_count": enriched["low_pf_flag"].astype("int16"),
                    "low_voltage_count": enriched["low_mean_voltage_flag"].astype(
                        "int16"
                    ),
                    "severe_voltage_count": enriched[
                        "severe_phase_voltage_flag"
                    ].astype("int16"),
                    "low_pf_active_power": enriched[POWER_COL]
                    .where(enriched["low_pf_flag"], 0)
                    .astype("float64"),
                    "low_pf_pfpq": enriched["pf_pq_pct"].where(
                        enriched["low_pf_flag"], 0
                    ),
                    "low_voltage_active_power": enriched[POWER_COL]
                    .where(enriched["low_mean_voltage_flag"], 0)
                    .astype("float64"),
                }
            )
            part = (
                window_frame.groupby(
                    [MODULE_COL, "bucket_code"], observed=True, sort=False
                )
                .agg(
                    rows=("active_power", "size"),
                    active_power_sum=("active_power", "sum"),
                    active_power_sq_sum=("active_power_sq", "sum"),
                    active_power_min=("active_power", "min"),
                    active_power_max=("active_power", "max"),
                    reactive_power_sum=("reactive_power", "sum"),
                    pf_vi_weighted_sum=("pf_vi_weighted", "sum"),
                    pf_pq_sum=("pf_pq", "sum"),
                    pf_gap_sum=("pf_gap", "sum"),
                    mean_phase_voltage_sum=("mean_phase_voltage", "sum"),
                    current_unbalance_sum=("current_unbalance", "sum"),
                    line_voltage_unbalance_sum=("line_voltage_unbalance", "sum"),
                    i2_loss_proxy_sum=("i2_loss_proxy", "sum"),
                    power_per_mean_amp_sum=("power_per_mean_amp", "sum"),
                    power_to_mean_vi_ratio_sum=(
                        "power_to_mean_vi_ratio",
                        "sum",
                    ),
                    reactive_ratio_sum=("reactive_ratio", "sum"),
                    low_pf_count=("low_pf_count", "sum"),
                    low_voltage_count=("low_voltage_count", "sum"),
                    severe_voltage_count=("severe_voltage_count", "sum"),
                    low_pf_active_power_sum=("low_pf_active_power", "sum"),
                    low_pf_pfpq_sum=("low_pf_pfpq", "sum"),
                    low_voltage_active_power_sum=(
                        "low_voltage_active_power",
                        "sum",
                    ),
                )
                .reset_index()
            )
            window_parts.append(part)

            anomaly_mask = (
                enriched["low_pf_flag"]
                | enriched["low_mean_voltage_flag"]
                | enriched["severe_phase_voltage_flag"]
            )
            anomaly_sink.write_chunk(enriched.loc[anomaly_mask, ANOMALY_COLUMNS])

            sample_n = min(config.sample_per_chunk, len(enriched))
            sample_parts.append(
                enriched.sample(
                    n=sample_n,
                    random_state=config.random_seed + chunk_number,
                )
            )
            for module, group in raw.groupby(
                MODULE_COL, sort=False, observed=True
            ):
                module_name = str(module)
                first_row = group.iloc[0]
                last_row = group.iloc[-1]
                if module_name not in module_first_energy:
                    module_first_energy[module_name] = int(first_row[ENERGY_COL])
                    module_first_localtime[module_name] = int(
                        first_row[LOCALTIME_COL]
                    )
                module_last_energy[module_name] = int(last_row[ENERGY_COL])
                module_last_localtime[module_name] = int(last_row[LOCALTIME_COL])
                last_timestamp[module_name] = int(last_row[TIME_COL])
                last_localtime[module_name] = int(last_row[LOCALTIME_COL])

            if progress is not None and (
                chunk_number == 1 or chunk_number % 5 == 0
            ):
                elapsed = time.perf_counter() - started
                progress(
                    f"chunk {chunk_number:>3} | rows {total_rows:>11,} | "
                    f"{elapsed:>7.1f}s"
                )

        if not window_parts or not sample_parts:
            raise ValueError("source CSV contains no data rows")

        parts = pd.concat(window_parts, ignore_index=True)
        sum_columns = [column for column in parts.columns if column.endswith("_sum")]
        final_agg: dict[str, str] = {
            "rows": "sum",
            "active_power_min": "min",
            "active_power_max": "max",
        }
        final_agg.update({column: "sum" for column in sum_columns})
        final_agg.update(
            {
                "low_pf_count": "sum",
                "low_voltage_count": "sum",
                "severe_voltage_count": "sum",
            }
        )
        windows = (
            parts.groupby([MODULE_COL, "bucket_code"], observed=True, sort=False)
            .agg(final_agg)
            .reset_index()
        )
        windows["window_start"] = pd.to_datetime(
            windows["bucket_code"].astype("int64").astype(str),
            format="%Y%m%d%H%M",
            errors="coerce",
        )
        windows["active_power_mean"] = (
            windows["active_power_sum"] / windows["rows"]
        )
        variance = (
            windows["active_power_sq_sum"] / windows["rows"]
            - windows["active_power_mean"].pow(2)
        )
        windows["active_power_std"] = np.sqrt(variance.clip(lower=0))
        derived_means = {
            "reactive_power_mean": "reactive_power_sum",
            "pf_vi_weighted_pct": "pf_vi_weighted_sum",
            "pf_pq_pct": "pf_pq_sum",
            "pf_gap_pct_point": "pf_gap_sum",
            "mean_phase_voltage": "mean_phase_voltage_sum",
            "current_unbalance_pct": "current_unbalance_sum",
            "line_voltage_unbalance_pct": "line_voltage_unbalance_sum",
            "i2_loss_proxy_pct": "i2_loss_proxy_sum",
            "power_per_mean_amp": "power_per_mean_amp_sum",
            "power_to_mean_vi_ratio": "power_to_mean_vi_ratio_sum",
            "reactive_ratio": "reactive_ratio_sum",
        }
        for result_column, sum_column in derived_means.items():
            windows[result_column] = windows[sum_column] / windows["rows"]

        expected_rows = (
            config.window_minutes * 60 / config.expected_interval_seconds
        )
        windows["coverage"] = (windows["rows"] / expected_rows).clip(upper=1)
        windows["duration_hours"] = (
            windows["rows"] * config.expected_interval_seconds / 3600
        )
        windows["active_power_time_native_hours"] = (
            windows["active_power_sum"]
            * config.expected_interval_seconds
            / 3600
        )
        windows["low_pf_exposure_pct"] = (
            windows["low_pf_count"] / windows["rows"] * 100
        )
        windows["low_voltage_exposure_pct"] = (
            windows["low_voltage_count"] / windows["rows"] * 100
        )
        windows["severe_voltage_exposure_pct"] = (
            windows["severe_voltage_count"] / windows["rows"] * 100
        )

        raw_sample = pd.concat(sample_parts, ignore_index=True)
        balanced_parts: list[pd.DataFrame] = []
        for module_index, (_, group) in enumerate(
            raw_sample.groupby(MODULE_COL, sort=True, observed=True)
        ):
            balanced_parts.append(
                group.sample(
                    n=min(config.sample_per_module, len(group)),
                    random_state=config.random_seed + module_index,
                )
            )
        sample = (
            pd.concat(balanced_parts, ignore_index=True)
            .sort_values([MODULE_COL, "local_datetime"])
            .reset_index(drop=True)
        )

        _ensure_source_unchanged(paths.data_path, source_stat)
        anomaly_sink_metadata = anomaly_sink.finalize()
        _fsync_directory(paths.output_dir)
        anomaly_record = _csv_artifact_record(paths.anomaly_cache_path)
        row_anomaly_cache = anomaly_sink_metadata.to_dict()
        row_anomaly_cache.update(
            {
                "file_size_bytes": anomaly_record["bytes"],
                "sha256": anomaly_record["sha256"],
            }
        )
        if anomaly_record["rows"] != row_anomaly_cache["cached_rows"]:
            raise RuntimeError("committed anomaly row count does not match sink metadata")

        module_energy: dict[str, dict[str, int | float]] = {}
        for module in sorted(module_counts):
            counter_native_delta = (
                module_last_energy[module] - module_first_energy[module]
            )
            integrated_power_native_hours = (
                integration_state.integrated_power_native_hours_by_module[module]
            )
            module_energy[module] = {
                "rows": int(module_counts[module]),
                "first_localtime": module_first_localtime[module],
                "last_localtime": module_last_localtime[module],
                "counter_energy_native_delta": int(counter_native_delta),
                "integrated_active_power_native_hours": float(
                    integrated_power_native_hours
                ),
                "integrated_interval_count": int(
                    integration_state.valid_interval_count_by_module[module]
                ),
                "excluded_interval_count": int(
                    integration_state.excluded_interval_count_by_module[module]
                ),
            }

        negative_steps = [
            item for item in timestamp_anomalies if item["diff_ms"] < 0
        ]
        duplicate_key_excess = int(
            sum(
                1
                + (-item["diff_ms"])
                // (config.expected_interval_seconds * 1000)
                for item in negative_steps
            )
        )
        timestamp_frame = pd.DataFrame(
            timestamp_anomalies,
            columns=TIMESTAMP_ANOMALY_COLUMNS,
        )

        window_record = _atomic_write_csv(windows, paths.window_cache_path)
        sample_record = _atomic_write_csv(sample, paths.sample_cache_path)
        timestamp_record = _atomic_write_csv(
            timestamp_frame, paths.timestamp_anomaly_cache_path
        )
        cache_artifacts = {
            "window": window_record,
            "sample": sample_record,
            "anomaly": anomaly_record,
            "timestamp": timestamp_record,
        }

        elapsed = time.perf_counter() - started
        analysis_config = build_analysis_config(config)
        if analysis_config != cache_manifest["analysis_config"]:
            raise RuntimeError("scan code or runtime changed while the scan was running")
        metadata: dict[str, Any] = {
            "cache_schema_version": CACHE_SCHEMA_VERSION,
            "cache_code_version": CACHE_CODE_VERSION,
            "cache_fingerprint": cache_manifest["cache_fingerprint"],
            "cache_manifest": cache_manifest,
            "provenance": build_provenance(
                data_path=paths.data_path,
                code_paths=_analysis_code_paths(),
                code_version=CACHE_CODE_VERSION,
                analysis_parameters=analysis_config,
                runtime_packages=("numpy", "pandas"),
                repository_path=_module_root(),
                known_data_sha256=cache_manifest["raw_file_identity"]["sha256"],
            ),
            "file_size_bytes": source_stat.st_size,
            "file_mtime_ns": source_stat.st_mtime_ns,
            "window_minutes": config.window_minutes,
            "expected_interval_seconds": config.expected_interval_seconds,
            "rows": int(total_rows),
            "columns": len(REQUIRED_COLUMNS),
            "raw_schema_preflight": {
                "schema_version": schema_report.schema_version,
                "schema_fingerprint": schema_report.schema_fingerprint,
                "columns": list(schema_report.columns),
                "sampled_rows": schema_report.sampled_rows,
                "header_policy": "exact_order_no_missing_no_extra",
            },
            "module_counts": dict(sorted(module_counts.items())),
            "operation_counts": dict(sorted(operation_counts.items())),
            "missing_counts": {
                key: int(value) for key, value in missing.items()
            },
            "quality_counts": {
                key: int(value) for key, value in quality.items()
            },
            "timestamp_interval_counts_ms": {
                str(key): int(value) for key, value in interval_counts.most_common()
            },
            "timestamp_duplicate_key_excess_estimate": duplicate_key_excess,
            "timestamp_duplicate_rows_in_groups_estimate": 2
            * duplicate_key_excess,
            "timestamp_anomaly_rows": int(len(timestamp_frame)),
            "power_integration": {
                "axis": "localtime",
                "method": "left_rectangle",
                "cadence_policy": "exact_only",
                "expected_interval_seconds": config.expected_interval_seconds,
                "valid_intervals": integration_state.total_valid_intervals,
                "excluded_intervals": integration_state.total_excluded_intervals,
            },
            "module_energy": module_energy,
            "sample_rows": int(len(sample)),
            "row_anomaly_rows": row_anomaly_cache["matched_rows"],
            "row_anomaly_cache": row_anomaly_cache,
            "cache_artifacts": cache_artifacts,
            "scan_seconds": elapsed,
        }
        provenance_code_hashes = {
            Path(record["path"]).name: record["sha256"]
            for record in metadata["provenance"]["generator"]["files"]
        }
        if provenance_code_hashes != analysis_config["analysis_code_sha256"]:
            raise RuntimeError("provenance code identity changed during cache commit")
        _ensure_source_unchanged(paths.data_path, source_stat)
        if build_analysis_config(config) != analysis_config:
            raise RuntimeError("scan code or runtime changed before metadata commit")
        _atomic_write_json(metadata, paths.metadata_cache_path)
        if progress is not None:
            progress(f"scan complete | {total_rows:,} rows | {elapsed:.1f}s")

        committed = _load_committed_result(paths, config, metadata)
        return replace(
            committed,
            data_source="scan",
        )
    except BaseException:
        if not anomaly_sink.finalized:
            anomaly_sink.abort()
        raise
    finally:
        if reader is not None:
            reader.close()


def scan_raw_csv(
    paths: ScanPaths,
    config: ScanConfig = DEFAULT_SCAN_CONFIG,
    *,
    progress: ProgressCallback | None = None,
) -> ScanResult:
    """Force a full scan and atomically commit its cache artifacts."""

    with _output_lock(paths):
        schema_report = preflight_rtu_csv(paths.data_path)
        source_stat = paths.data_path.stat()
        if _stat_identity(source_stat) != (
            schema_report.file_size_bytes,
            schema_report.source_mtime_ns,
        ):
            raise RuntimeError("source changed after schema preflight")
        manifest = expected_cache_manifest(paths, config)
        _ensure_source_unchanged(paths.data_path, source_stat)
        return _scan_raw_csv_unlocked(
            paths, config, manifest, progress, source_stat, schema_report
        )


def load_or_scan(
    paths: ScanPaths,
    config: ScanConfig = DEFAULT_SCAN_CONFIG,
    *,
    force_rescan: bool = False,
    progress: ProgressCallback | None = None,
) -> ScanResult:
    """Load a fully verified cache or run and commit a new full scan."""

    if not isinstance(force_rescan, bool):
        raise TypeError("force_rescan must be boolean")
    with _output_lock(paths):
        schema_report = preflight_rtu_csv(paths.data_path)
        source_stat = paths.data_path.stat()
        if _stat_identity(source_stat) != (
            schema_report.file_size_bytes,
            schema_report.source_mtime_ns,
        ):
            raise RuntimeError("source changed after schema preflight")
        manifest = expected_cache_manifest(paths, config)
        _ensure_source_unchanged(paths.data_path, source_stat)
        metadata = _current_cache_metadata(
            paths,
            manifest,
            force_rescan=force_rescan,
        )
        if metadata is not None:
            result = _load_committed_result(paths, config, metadata)
            _ensure_source_unchanged(paths.data_path, source_stat)
            return result
        return _scan_raw_csv_unlocked(
            paths, config, manifest, progress, source_stat, schema_report
        )


def _cli_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Build or load the detailed RTU efficiency scan cache."
    )
    parser.add_argument("--data-path", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--force-rescan", action="store_true")
    parser.add_argument("--chunksize", type=int)
    parser.add_argument("--sample-per-chunk", type=int)
    parser.add_argument("--sample-per-module", type=int)
    parser.add_argument("--anomaly-cache-max-rows", type=int)
    return parser


def cli(argv: list[str] | None = None) -> int:
    """CLI entrypoint; stdout contains one privacy-safe JSON summary."""

    args = _cli_parser().parse_args(argv)
    overrides = {
        key: value
        for key, value in {
            "chunksize": args.chunksize,
            "sample_per_chunk": args.sample_per_chunk,
            "sample_per_module": args.sample_per_module,
            "anomaly_cache_max_rows": args.anomaly_cache_max_rows,
        }.items()
        if value is not None
    }
    config = replace(DEFAULT_SCAN_CONFIG, **overrides)
    paths = ScanPaths(data_path=args.data_path, output_dir=args.output_dir)
    result = load_or_scan(
        paths,
        config=config,
        force_rescan=args.force_rescan,
        progress=lambda message: print(message, file=sys.stderr),
    )
    anomaly_info = result.metadata["row_anomaly_cache"]
    summary = {
        "data_source": result.data_source,
        "rows": int(result.metadata["rows"]),
        "modules": int(len(result.metadata["module_counts"])),
        "windows": int(len(result.windows)),
        "valid_windows": int(len(result.valid_windows)),
        "sample_rows": int(len(result.sample)),
        "anomalies_matched": int(anomaly_info["matched_rows"]),
        "anomalies_cached": int(anomaly_info["cached_rows"]),
        "anomalies_dropped": int(anomaly_info["dropped_rows"]),
        "cache_fingerprint": result.metadata["cache_fingerprint"],
    }
    print(json.dumps(summary, ensure_ascii=False, sort_keys=True, allow_nan=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(cli())
