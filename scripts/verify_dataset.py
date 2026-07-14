#!/usr/bin/env python3
"""Verify the release archive and atomically materialize its private RTU CSV."""

from __future__ import annotations

import argparse
import hashlib
import os
import re
import sys
import tempfile
import zipfile
from pathlib import Path
from typing import BinaryIO

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from rtu_schema import RtuSchemaError, preflight_rtu_csv, preflight_rtu_csv_stream


HASH_CHUNK_SIZE = 8 * 1024 * 1024
SHA256_PATTERN = re.compile(r"^[0-9a-f]{64}$")


class DatasetIntegrityError(RuntimeError):
    """Raised when a dataset artifact differs from its committed contract."""


def _preflight_path(path: Path) -> None:
    try:
        preflight_rtu_csv(path)
    except RtuSchemaError as exc:
        raise DatasetIntegrityError(f"CSV schema mismatch: {exc}") from exc


def _preflight_stream(stream: BinaryIO, member_name: str) -> None:
    try:
        preflight_rtu_csv_stream(stream, source_name=member_name)
    except RtuSchemaError as exc:
        raise DatasetIntegrityError(f"CSV schema mismatch: {exc}") from exc


def read_sha256_checksum(path: str | Path) -> str:
    """Read the first checksum token and require canonical lowercase SHA-256."""
    checksum_path = Path(path)
    tokens = checksum_path.read_text(encoding="utf-8").split()
    if not tokens or not SHA256_PATTERN.fullmatch(tokens[0]):
        raise DatasetIntegrityError(f"Invalid SHA-256 checksum file: {checksum_path}")
    return tokens[0]


def sha256_file(path: str | Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for chunk in iter(lambda: stream.read(HASH_CHUNK_SIZE), b""):
            digest.update(chunk)
    return digest.hexdigest()


def verify_archive(
    archive_path: str | Path,
    checksum_path: str | Path,
) -> str:
    """Verify the downloaded ZIP against the committed release checksum."""
    archive = Path(archive_path)
    expected = read_sha256_checksum(checksum_path)
    actual = sha256_file(archive)
    if actual != expected:
        raise DatasetIntegrityError(
            f"Archive SHA-256 mismatch: expected {expected}, got {actual}"
        )
    return actual


def _copy_and_hash(source: BinaryIO, destination: BinaryIO) -> tuple[str, int]:
    digest = hashlib.sha256()
    total = 0
    while chunk := source.read(HASH_CHUNK_SIZE):
        destination.write(chunk)
        digest.update(chunk)
        total += len(chunk)
    return digest.hexdigest(), total


def _single_member(bundle: zipfile.ZipFile, member_name: str) -> zipfile.ZipInfo:
    matches = [item for item in bundle.infolist() if item.filename == member_name]
    if len(matches) != 1:
        raise DatasetIntegrityError(
            f"Archive must contain exactly one {member_name!r} member; found {len(matches)}"
        )
    info = matches[0]
    if info.is_dir() or info.flag_bits & 0x1:
        raise DatasetIntegrityError(f"Archive member is not a readable regular file: {member_name}")
    return info


def verify_or_extract_csv(
    *,
    archive_path: str | Path,
    csv_path: str | Path,
    csv_checksum_path: str | Path,
    member_name: str = "rtu_data_full.csv",
) -> str:
    """Verify an existing CSV or extract it to a temporary file and promote atomically.

    Existing files are never overwritten. A corrupt or partial existing CSV is
    reported so the operator can preserve it for diagnosis or remove it
    explicitly before retrying.
    """
    archive = Path(archive_path)
    csv = Path(csv_path)
    expected_csv_sha = read_sha256_checksum(csv_checksum_path)

    with zipfile.ZipFile(archive) as bundle:
        info = _single_member(bundle, member_name)
        with bundle.open(info, "r") as source:
            _preflight_stream(source, member_name)
        if csv.exists():
            before = csv.stat()
            if before.st_size != info.file_size:
                raise DatasetIntegrityError(
                    f"Existing CSV size mismatch: expected {info.file_size}, got {before.st_size}"
                )
            _preflight_path(csv)
            actual_csv_sha = sha256_file(csv)
            after = csv.stat()
            if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
                raise DatasetIntegrityError("Existing CSV changed while it was verified")
            if actual_csv_sha != expected_csv_sha:
                raise DatasetIntegrityError(
                    f"Existing CSV SHA-256 mismatch: expected {expected_csv_sha}, "
                    f"got {actual_csv_sha}"
                )
            return "verified"

        csv.parent.mkdir(parents=True, exist_ok=True)
        temporary_path: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w+b",
                prefix=f".{csv.name}.",
                suffix=".partial",
                dir=csv.parent,
                delete=False,
            ) as temporary:
                temporary_path = Path(temporary.name)
                with bundle.open(info, "r") as source:
                    actual_csv_sha, extracted_bytes = _copy_and_hash(source, temporary)
                temporary.flush()
                os.fsync(temporary.fileno())

            if extracted_bytes != info.file_size:
                raise DatasetIntegrityError(
                    f"Extracted CSV size mismatch: expected {info.file_size}, got {extracted_bytes}"
                )
            if actual_csv_sha != expected_csv_sha:
                raise DatasetIntegrityError(
                    f"Extracted CSV SHA-256 mismatch: expected {expected_csv_sha}, "
                    f"got {actual_csv_sha}"
                )
            if csv.exists():
                raise DatasetIntegrityError(
                    f"CSV appeared during extraction and was not overwritten: {csv}"
                )
            os.chmod(temporary_path, 0o600)
            os.replace(temporary_path, csv)
            temporary_path = None
            return "extracted"
        finally:
            if temporary_path is not None:
                temporary_path.unlink(missing_ok=True)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", type=Path, required=True)
    parser.add_argument("--archive-checksum", type=Path, required=True)
    parser.add_argument("--csv", type=Path, required=True)
    parser.add_argument("--csv-checksum", type=Path, required=True)
    parser.add_argument("--member", default="rtu_data_full.csv")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        archive_sha = verify_archive(args.archive, args.archive_checksum)
        csv_status = verify_or_extract_csv(
            archive_path=args.archive,
            csv_path=args.csv,
            csv_checksum_path=args.csv_checksum,
            member_name=args.member,
        )
        csv_sha = read_sha256_checksum(args.csv_checksum)
    except (DatasetIntegrityError, OSError, zipfile.BadZipFile) as exc:
        print(f"Dataset integrity error: {exc}", file=sys.stderr)
        return 1

    print(f"Archive SHA-256 verified: {archive_sha}")
    print(f"CSV {csv_status}: {args.csv} | SHA-256 {csv_sha}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
