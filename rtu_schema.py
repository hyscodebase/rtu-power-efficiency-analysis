"""Shared fail-closed schema contract for the private RTU source CSV.

The source is schemaless CSV, so column identity/order can be checked from the
header and token compatibility can be probed before an expensive hash or full
scan.  Every later pandas chunk is parsed into deliberately wide dtypes, then
validated and normalized here.  The bounded preflight is an early rejection
layer, not a claim that unscanned rows were validated.
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import math
import stat
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, BinaryIO


RTU_SCHEMA_VERSION = 1
DEFAULT_PREFLIGHT_ROWS = 4_096

MODULE_COLUMN = "module(equipment)"
TIMESTAMP_COLUMN = "timestamp"
LOCALTIME_COLUMN = "localtime"
OPERATION_COLUMN = "operation"
ACCUMULATED_ENERGY_COLUMN = "accumActiveEnergy"

RTU_FLOAT_COLUMNS = (
    "voltageR",
    "voltageS",
    "voltageT",
    "voltageRS",
    "voltageST",
    "voltageTR",
    "currentR",
    "currentS",
    "currentT",
    "activePower",
    "powerFactorR",
    "powerFactorS",
    "powerFactorT",
    "reactivePowerLagging",
)
RTU_INTEGER_COLUMNS = (
    TIMESTAMP_COLUMN,
    LOCALTIME_COLUMN,
    OPERATION_COLUMN,
    ACCUMULATED_ENERGY_COLUMN,
)
RTU_NUMERIC_COLUMNS = (
    *RTU_FLOAT_COLUMNS,
    ACCUMULATED_ENERGY_COLUMN,
)
RTU_COLUMNS = (
    MODULE_COLUMN,
    TIMESTAMP_COLUMN,
    LOCALTIME_COLUMN,
    OPERATION_COLUMN,
    "voltageR",
    "voltageS",
    "voltageT",
    "voltageRS",
    "voltageST",
    "voltageTR",
    "currentR",
    "currentS",
    "currentT",
    "activePower",
    "powerFactorR",
    "powerFactorS",
    "powerFactorT",
    "reactivePowerLagging",
    ACCUMULATED_ENERGY_COLUMN,
)

_INT64_MIN = -(2**63)
_INT64_MAX = 2**63 - 1
_FLOAT32_MAX = 3.4028234663852886e38
_INTEGER_RANGES = {
    TIMESTAMP_COLUMN: (_INT64_MIN, _INT64_MAX),
    LOCALTIME_COLUMN: (_INT64_MIN, _INT64_MAX),
    OPERATION_COLUMN: (-128, 127),
    ACCUMULATED_ENERGY_COLUMN: (_INT64_MIN, _INT64_MAX),
}
_PANDAS_NULL_TOKENS = frozenset(
    {
        "",
        "#N/A",
        "#N/A N/A",
        "#NA",
        "-1.#IND",
        "-1.#QNAN",
        "-NaN",
        "-nan",
        "1.#IND",
        "1.#QNAN",
        "<NA>",
        "N/A",
        "NA",
        "NULL",
        "NaN",
        "None",
        "n/a",
        "nan",
        "null",
    }
)


class RtuSchemaError(ValueError):
    """Raised when the raw CSV differs from the declared RTU schema."""


@dataclass(frozen=True)
class RtuSchemaReport:
    """Privacy-safe result of a bounded source preflight."""

    schema_version: int
    schema_fingerprint: str
    columns: tuple[str, ...]
    sampled_rows: int
    file_size_bytes: int | None
    source_mtime_ns: int | None


def _base_schema_contract() -> dict[str, object]:
    logical_types = {
        MODULE_COLUMN: "required_text",
        **{column: "int64" for column in RTU_INTEGER_COLUMNS},
        **{
            column: "nullable_finite_float32_compatible"
            for column in RTU_FLOAT_COLUMNS
        },
    }
    logical_types[OPERATION_COLUMN] = "int8"
    return {
        "schema_version": RTU_SCHEMA_VERSION,
        "columns": list(RTU_COLUMNS),
        "header_policy": "exact_order_no_missing_no_extra",
        "logical_types": logical_types,
        "nullable_tokens": sorted(_PANDAS_NULL_TOKENS),
        "localtime_format": "%Y%m%d%H%M%S (year 1000-9999)",
        "preflight_rows": DEFAULT_PREFLIGHT_ROWS,
        "later_rows": "wide_parse_validate_then_normalize_each_chunk",
        "full_scan_policy": {
            "integer_parse": "string_then_ascii_integer_and_exact_range",
            "float_parse": "float64_then_finite_shared_float32_range",
            "localtime_validation": "14_ascii_digits_and_valid_calendar_value",
            "consumer_normalization": {
                "operation": "int8",
                "other_integers": "int64",
                "floats": "consumer_float32_or_float64",
                "module": "consumer_string_or_category",
            },
        },
        "pandas_reader": {
            "engine": "python",
            "encoding": "utf-8",
            "keep_default_na": False,
            "nullable_columns": list(RTU_FLOAT_COLUMNS),
            "skip_blank_lines": False,
            "on_bad_lines": "error",
        },
    }


RTU_SCHEMA_FINGERPRINT = hashlib.sha256(
    json.dumps(
        _base_schema_contract(),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
).hexdigest()


def rtu_schema_contract() -> dict[str, object]:
    """Return the path-free JSON-safe schema contract bound to provenance."""

    return {
        **_base_schema_contract(),
        "schema_fingerprint": RTU_SCHEMA_FINGERPRINT,
    }


def build_pandas_read_dtypes(*, module_dtype: str, float_dtype: str) -> dict[str, str]:
    """Build consumer dtypes without changing each analysis' numeric precision."""

    if module_dtype not in {"category", "string"}:
        raise ValueError("module_dtype must be 'category' or 'string'")
    if float_dtype not in {"float32", "float64"}:
        raise ValueError("float_dtype must be 'float32' or 'float64'")
    return {
        MODULE_COLUMN: module_dtype,
        TIMESTAMP_COLUMN: "int64",
        LOCALTIME_COLUMN: "int64",
        OPERATION_COLUMN: "int8",
        ACCUMULATED_ENERGY_COLUMN: "int64",
        **{column: float_dtype for column in RTU_FLOAT_COLUMNS},
    }


def build_pandas_parse_dtypes() -> dict[str, str]:
    """Return wide full-scan dtypes that cannot silently wrap integer values.

    Integer tokens remain strings until their lexical form and exact range are
    validated.  Floats use float64 so a consumer requesting float32 can reject
    finite values outside the float32 range before narrowing.
    """

    return {
        MODULE_COLUMN: "string",
        **{column: "string" for column in RTU_INTEGER_COLUMNS},
        **{column: "float64" for column in RTU_FLOAT_COLUMNS},
    }


def build_pandas_read_csv_options() -> dict[str, Any]:
    """Return explicit fail-closed options for every raw pandas reader.

    The Python parser is intentional: the C chunk parser can silently discard
    an extra field when it occurs in the first record of a later chunk.  NA
    tokens apply only to nullable measurement columns; required text and
    integer fields retain their tokens for privacy-safe validation here.
    """

    return {
        "dtype": build_pandas_parse_dtypes(),
        "engine": "python",
        "encoding": "utf-8",
        "keep_default_na": False,
        "na_values": {
            column: sorted(_PANDAS_NULL_TOKENS) for column in RTU_FLOAT_COLUMNS
        },
        "skip_blank_lines": False,
        "on_bad_lines": "error",
    }


def _first_bad_row(mask: Any, *, row_offset: int) -> int:
    safe_mask = mask.fillna(True)
    positions = safe_mask.to_numpy().nonzero()[0]
    if len(positions) == 0:
        raise AssertionError("bad-row lookup received an empty mask")
    return row_offset + int(positions[0]) + 2


def _raise_column_error(
    source_name: str,
    column: str,
    mask: Any,
    *,
    row_offset: int,
    expectation: str,
) -> None:
    row_number = _first_bad_row(mask, row_offset=row_offset)
    raise _schema_error(
        Path(source_name).name,
        f"row {row_number} column {column!r} {expectation}",
    )


def _integer_range_mask(tokens: Any, column: str) -> Any:
    negative = tokens.str.startswith("-")
    magnitude = tokens.str.lstrip("+-").str.lstrip("0").replace("", "0")
    minimum, maximum = _INTEGER_RANGES[column]
    positive_limit = str(maximum)
    negative_limit = str(abs(minimum))
    magnitude_length = magnitude.str.len()
    positive_bad = (~negative) & (
        (magnitude_length > len(positive_limit))
        | ((magnitude_length == len(positive_limit)) & (magnitude > positive_limit))
    )
    negative_bad = negative & (
        (magnitude_length > len(negative_limit))
        | ((magnitude_length == len(negative_limit)) & (magnitude > negative_limit))
    )
    return positive_bad | negative_bad


def validate_and_normalize_rtu_frame(
    frame: Any,
    *,
    module_dtype: str,
    float_dtype: str,
    source_name: str = "rtu_data_full.csv",
    row_offset: int = 0,
) -> Any:
    """Fail closed on one full-scan chunk, then apply consumer dtypes.

    Error text contains only the source basename, physical row number, column,
    and expected type/range.  It never includes raw telemetry or equipment IDs.
    The input frame is normalized in place and returned to avoid doubling the
    peak memory of large chunks.
    """

    if module_dtype not in {"category", "string"}:
        raise ValueError("module_dtype must be 'category' or 'string'")
    if float_dtype not in {"float32", "float64"}:
        raise ValueError("float_dtype must be 'float32' or 'float64'")
    if isinstance(row_offset, bool) or not isinstance(row_offset, int) or row_offset < 0:
        raise ValueError("row_offset must be a non-negative integer")
    if tuple(frame.columns) != RTU_COLUMNS:
        _validate_header(list(frame.columns), Path(source_name).name)

    module = frame[MODULE_COLUMN]
    module_text = module.astype("string")
    module_missing = (
        module_text.isna()
        | module_text.str.strip().eq("")
        | module_text.str.strip().isin(_PANDAS_NULL_TOKENS)
    )
    if bool(module_missing.any()):
        _raise_column_error(
            source_name,
            MODULE_COLUMN,
            module_missing,
            row_offset=row_offset,
            expectation="is empty or a reserved null token",
        )

    normalized_integers: dict[str, Any] = {}
    for column in RTU_INTEGER_COLUMNS:
        tokens = frame[column].astype("string").str.strip()
        missing = tokens.isna() | tokens.eq("")
        if bool(missing.any()):
            _raise_column_error(
                source_name,
                column,
                missing,
                row_offset=row_offset,
                expectation="is empty",
            )
        lexical_bad = ~tokens.str.fullmatch(r"[+-]?[0-9]+", na=False)
        if bool(lexical_bad.any()):
            _raise_column_error(
                source_name,
                column,
                lexical_bad,
                row_offset=row_offset,
                expectation="is not a base-10 integer",
            )
        range_bad = _integer_range_mask(tokens, column)
        if bool(range_bad.any()):
            _raise_column_error(
                source_name,
                column,
                range_bad,
                row_offset=row_offset,
                expectation="is outside its declared integer range",
            )
        if column == LOCALTIME_COLUMN:
            localtime_shape_bad = ~tokens.str.fullmatch(r"[1-9][0-9]{13}", na=False)
            if bool(localtime_shape_bad.any()):
                _raise_column_error(
                    source_name,
                    column,
                    localtime_shape_bad,
                    row_offset=row_offset,
                    expectation=(
                        "is not a 14-digit local wall-clock value with year 1000-9999"
                    ),
                )
            import pandas as pd

            invalid_calendar = pd.to_datetime(
                tokens,
                format="%Y%m%d%H%M%S",
                errors="coerce",
            ).isna()
            if bool(invalid_calendar.any()):
                _raise_column_error(
                    source_name,
                    column,
                    invalid_calendar,
                    row_offset=row_offset,
                    expectation="is not a valid calendar value",
                )
        normalized_integers[column] = tokens.astype("int64")

    import numpy as np
    import pandas as pd

    normalized_floats: dict[str, Any] = {}
    for column in RTU_FLOAT_COLUMNS:
        values = frame[column]
        if pd.api.types.is_numeric_dtype(values.dtype):
            numeric = values if str(values.dtype) == "float64" else values.astype("float64")
            invalid_numeric = pd.Series(False, index=values.index)
        else:
            raw_tokens = values.astype("string")
            allowed_missing = raw_tokens.isna() | raw_tokens.isin(_PANDAS_NULL_TOKENS)
            tokens = raw_tokens.str.strip()
            numeric = pd.to_numeric(tokens.mask(allowed_missing), errors="coerce")
            invalid_numeric = numeric.isna() & ~allowed_missing
        if bool(invalid_numeric.any()):
            _raise_column_error(
                source_name,
                column,
                invalid_numeric,
                row_offset=row_offset,
                expectation="is not numeric",
            )
        nonfinite = numeric.notna() & ~np.isfinite(numeric)
        if bool(nonfinite.any()):
            _raise_column_error(
                source_name,
                column,
                nonfinite,
                row_offset=row_offset,
                expectation="is not finite",
            )
        outside_float32 = numeric.notna() & (numeric.abs() > _FLOAT32_MAX)
        if bool(outside_float32.any()):
            _raise_column_error(
                source_name,
                column,
                outside_float32,
                row_offset=row_offset,
                expectation="is outside the shared finite float32 range",
            )
        normalized_floats[column] = numeric.astype(float_dtype)

    frame[MODULE_COLUMN] = module_text.astype(module_dtype)
    for column, values in normalized_integers.items():
        frame[column] = values.astype("int8" if column == OPERATION_COLUMN else "int64")
    for column, values in normalized_floats.items():
        frame[column] = values
    return frame


def _schema_error(source_name: str, message: str) -> RtuSchemaError:
    return RtuSchemaError(f"{source_name}: {message}")


def _validate_header(header: list[str], source_name: str) -> None:
    if tuple(header) == RTU_COLUMNS:
        return

    missing = [column for column in RTU_COLUMNS if column not in header]
    unexpected = [column for column in header if column not in RTU_COLUMNS]
    duplicates = sorted({column for column in header if header.count(column) > 1})
    details: list[str] = []
    if missing:
        details.append(f"missing={missing}")
    if unexpected:
        details.append(f"unexpected={unexpected}")
    if duplicates:
        details.append(f"duplicates={duplicates}")
    if not details:
        details.append("column order differs")
    raise _schema_error(
        source_name,
        "header must exactly match the 19-column RTU contract (" + "; ".join(details) + ")",
    )


def _validate_integer_token(token: str, column: str, row_number: int, source_name: str) -> None:
    stripped = token.strip()
    if not stripped:
        raise _schema_error(source_name, f"row {row_number} column {column!r} is empty")
    if stripped[0] in "+-":
        digits = stripped[1:]
    else:
        digits = stripped
    if not digits.isascii() or not digits.isdigit():
        raise _schema_error(
            source_name,
            f"row {row_number} column {column!r} is not a base-10 integer",
        )
    value = int(stripped)
    minimum, maximum = _INTEGER_RANGES[column]
    if value < minimum or value > maximum:
        raise _schema_error(
            source_name,
            f"row {row_number} column {column!r} is outside its declared integer range",
        )
    if column == LOCALTIME_COLUMN:
        if len(stripped) != 14 or stripped[0] in "+-0":
            raise _schema_error(
                source_name,
                (
                    f"row {row_number} column {column!r} is not a 14-digit "
                    "local wall-clock value with year 1000-9999"
                ),
            )
        try:
            datetime.strptime(stripped, "%Y%m%d%H%M%S")
        except ValueError as exc:
            raise _schema_error(
                source_name,
                f"row {row_number} column {column!r} is not a valid calendar value",
            ) from exc


def _validate_float_token(token: str, column: str, row_number: int, source_name: str) -> None:
    if token in _PANDAS_NULL_TOKENS:
        return
    stripped = token.strip()
    try:
        value = float(stripped)
    except ValueError as exc:
        raise _schema_error(
            source_name,
            f"row {row_number} column {column!r} is not numeric",
        ) from exc
    if not math.isfinite(value):
        raise _schema_error(
            source_name,
            f"row {row_number} column {column!r} is not finite",
        )
    if abs(value) > _FLOAT32_MAX:
        raise _schema_error(
            source_name,
            f"row {row_number} column {column!r} is outside the shared finite float32 range",
        )


def _validate_row(row: list[str], row_number: int, source_name: str) -> None:
    if len(row) != len(RTU_COLUMNS):
        raise _schema_error(
            source_name,
            f"row {row_number} has {len(row)} fields; expected {len(RTU_COLUMNS)}",
        )
    values = dict(zip(RTU_COLUMNS, row, strict=True))
    module = values[MODULE_COLUMN].strip()
    if not module or module in _PANDAS_NULL_TOKENS:
        raise _schema_error(
            source_name,
            f"row {row_number} column {MODULE_COLUMN!r} is empty or a reserved null token",
        )
    for column in RTU_INTEGER_COLUMNS:
        _validate_integer_token(values[column], column, row_number, source_name)
    for column in RTU_FLOAT_COLUMNS:
        _validate_float_token(values[column], column, row_number, source_name)


def _require_sample_rows(sample_rows: int) -> None:
    if isinstance(sample_rows, bool) or not isinstance(sample_rows, int) or sample_rows <= 0:
        raise ValueError("sample_rows must be a positive integer")


def _preflight_reader(
    reader: object,
    *,
    source_name: str,
    sample_rows: int,
) -> int:
    try:
        header = next(reader)  # type: ignore[arg-type]
    except StopIteration as exc:
        raise _schema_error(source_name, "CSV is empty") from exc
    _validate_header(header, source_name)
    sampled_rows = 0
    for row_number, row in enumerate(reader, start=2):  # type: ignore[arg-type]
        _validate_row(row, row_number, source_name)
        sampled_rows += 1
        if sampled_rows >= sample_rows:
            break
    if sampled_rows == 0:
        raise _schema_error(source_name, "CSV has a header but no data rows")
    return sampled_rows


def preflight_rtu_csv_stream(
    stream: BinaryIO,
    *,
    source_name: str = "rtu_data_full.csv",
    sample_rows: int = DEFAULT_PREFLIGHT_ROWS,
) -> RtuSchemaReport:
    """Probe a binary CSV stream; the caller retains ownership of the stream."""

    _require_sample_rows(sample_rows)
    wrapper = io.TextIOWrapper(stream, encoding="utf-8", newline="")
    try:
        sampled_rows = _preflight_reader(
            csv.reader(wrapper, strict=True),
            source_name=Path(source_name).name,
            sample_rows=sample_rows,
        )
    except UnicodeDecodeError as exc:
        raise _schema_error(Path(source_name).name, "source is not valid UTF-8 CSV") from exc
    except csv.Error as exc:
        raise _schema_error(
            Path(source_name).name,
            f"invalid CSV syntax near line {exc}",
        ) from exc
    finally:
        wrapper.detach()
    return RtuSchemaReport(
        schema_version=RTU_SCHEMA_VERSION,
        schema_fingerprint=RTU_SCHEMA_FINGERPRINT,
        columns=RTU_COLUMNS,
        sampled_rows=sampled_rows,
        file_size_bytes=None,
        source_mtime_ns=None,
    )


def preflight_rtu_csv(
    path: str | Path,
    *,
    sample_rows: int = DEFAULT_PREFLIGHT_ROWS,
) -> RtuSchemaReport:
    """Validate exact header and a bounded type probe without exposing row data.

    The source is read only through ``sample_rows`` data records.  Consumers
    must run every subsequent chunk through
    :func:`validate_and_normalize_rtu_frame` so incompatible late values still
    fail closed before analysis or cache promotion.
    """

    _require_sample_rows(sample_rows)

    source = Path(path)
    source_name = source.name
    before = source.stat()
    if not stat.S_ISREG(before.st_mode):
        raise _schema_error(source_name, "source is not a regular file")

    sampled_rows = 0
    try:
        with source.open("r", encoding="utf-8", newline="") as stream:
            reader = csv.reader(stream, strict=True)
            sampled_rows = _preflight_reader(
                reader,
                source_name=source_name,
                sample_rows=sample_rows,
            )
    except UnicodeDecodeError as exc:
        raise _schema_error(source_name, "source is not valid UTF-8 CSV") from exc
    except csv.Error as exc:
        raise _schema_error(source_name, f"invalid CSV syntax near line {exc}") from exc

    after = source.stat()
    if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
        raise _schema_error(source_name, "source changed during schema preflight")

    return RtuSchemaReport(
        schema_version=RTU_SCHEMA_VERSION,
        schema_fingerprint=RTU_SCHEMA_FINGERPRINT,
        columns=RTU_COLUMNS,
        sampled_rows=sampled_rows,
        file_size_bytes=before.st_size,
        source_mtime_ns=before.st_mtime_ns,
    )
