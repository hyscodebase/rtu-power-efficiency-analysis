from __future__ import annotations

import hashlib
import tempfile
import unittest
import warnings
import zipfile
from pathlib import Path

from scripts.verify_dataset import (
    DatasetIntegrityError,
    read_sha256_checksum,
    verify_archive,
    verify_or_extract_csv,
)
from rtu_schema import RTU_COLUMNS


MEMBER = "rtu_data_full.csv"


class DatasetVerifierTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        header = ",".join(RTU_COLUMNS)
        rows = (
            "SECRET-EQUIPMENT-A,1733011200000,20241201000000,1,230,231,229,398,400,399,10,11,9,3000,95,95,95,500,1000",
            "SECRET-EQUIPMENT-B,1733011205000,20241201000005,1,230,231,229,398,400,399,10,11,9,3001,95,95,95,501,1001",
        )
        self.payload = f"{header}\n{'\n'.join(rows)}\n".encode()
        self.archive = self.root / "dataset.zip"
        self.archive_checksum = self.root / "dataset.zip.sha256"
        self.csv_checksum = self.root / "dataset.csv.sha256"
        self.csv = self.root / MEMBER
        self._write_archive(self.payload)
        self._write_checksum(self.archive_checksum, self.archive.read_bytes(), self.archive.name)
        self._write_checksum(self.csv_checksum, self.payload, MEMBER)

    def tearDown(self) -> None:
        self.temporary.cleanup()

    def _write_archive(self, payload: bytes, *, member: str = MEMBER) -> None:
        with zipfile.ZipFile(self.archive, "w", compression=zipfile.ZIP_DEFLATED) as bundle:
            bundle.writestr(member, payload)

    @staticmethod
    def _write_checksum(path: Path, payload: bytes, name: str) -> None:
        digest = hashlib.sha256(payload).hexdigest()
        path.write_text(f"{digest}  {name}\n", encoding="utf-8")

    def test_archive_and_new_csv_are_verified_before_atomic_promotion(self) -> None:
        self.assertEqual(
            verify_archive(self.archive, self.archive_checksum),
            hashlib.sha256(self.archive.read_bytes()).hexdigest(),
        )

        status = verify_or_extract_csv(
            archive_path=self.archive,
            csv_path=self.csv,
            csv_checksum_path=self.csv_checksum,
        )

        self.assertEqual(status, "extracted")
        self.assertEqual(self.csv.read_bytes(), self.payload)
        self.assertEqual(list(self.root.glob(f".{MEMBER}.*.partial")), [])

    def test_existing_valid_csv_is_verified_without_rewrite(self) -> None:
        self.csv.write_bytes(self.payload)
        before = self.csv.stat()

        status = verify_or_extract_csv(
            archive_path=self.archive,
            csv_path=self.csv,
            csv_checksum_path=self.csv_checksum,
        )

        after = self.csv.stat()
        self.assertEqual(status, "verified")
        self.assertEqual((before.st_size, before.st_mtime_ns), (after.st_size, after.st_mtime_ns))

    def test_existing_corrupt_csv_is_rejected_and_preserved(self) -> None:
        corrupt = b"x" * len(self.payload)
        self.csv.write_bytes(corrupt)

        with self.assertRaisesRegex(DatasetIntegrityError, "CSV schema mismatch"):
            verify_or_extract_csv(
                archive_path=self.archive,
                csv_path=self.csv,
                csv_checksum_path=self.csv_checksum,
            )

        self.assertEqual(self.csv.read_bytes(), corrupt)

    def test_schema_drift_is_rejected_before_partial_promotion(self) -> None:
        header, *rows = self.payload.decode().splitlines()
        drifted = f"{header},unexpected\n{rows[0]},1\n".encode()
        self._write_archive(drifted)
        self._write_checksum(self.csv_checksum, drifted, MEMBER)

        with self.assertRaisesRegex(DatasetIntegrityError, "unexpected"):
            verify_or_extract_csv(
                archive_path=self.archive,
                csv_path=self.csv,
                csv_checksum_path=self.csv_checksum,
            )

        self.assertFalse(self.csv.exists())
        self.assertEqual(list(self.root.glob(f".{MEMBER}.*.partial")), [])

    def test_bad_archive_checksum_is_rejected(self) -> None:
        self.archive_checksum.write_text(f"{'0' * 64}  {self.archive.name}\n", encoding="utf-8")

        with self.assertRaisesRegex(DatasetIntegrityError, "Archive SHA-256 mismatch"):
            verify_archive(self.archive, self.archive_checksum)

    def test_bad_csv_checksum_removes_partial_extraction(self) -> None:
        self.csv_checksum.write_text(f"{'0' * 64}  {MEMBER}\n", encoding="utf-8")

        with self.assertRaisesRegex(DatasetIntegrityError, "Extracted CSV SHA-256 mismatch"):
            verify_or_extract_csv(
                archive_path=self.archive,
                csv_path=self.csv,
                csv_checksum_path=self.csv_checksum,
            )

        self.assertFalse(self.csv.exists())
        self.assertEqual(list(self.root.glob(f".{MEMBER}.*.partial")), [])

    def test_invalid_checksum_and_ambiguous_archive_member_are_rejected(self) -> None:
        self.csv_checksum.write_text("not-a-checksum\n", encoding="utf-8")
        with self.assertRaisesRegex(DatasetIntegrityError, "Invalid SHA-256"):
            read_sha256_checksum(self.csv_checksum)

        self._write_checksum(self.csv_checksum, self.payload, MEMBER)
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", UserWarning)
            with zipfile.ZipFile(self.archive, "w") as bundle:
                bundle.writestr(MEMBER, self.payload)
                bundle.writestr(MEMBER, self.payload)
        with self.assertRaisesRegex(DatasetIntegrityError, "exactly one"):
            verify_or_extract_csv(
                archive_path=self.archive,
                csv_path=self.csv,
                csv_checksum_path=self.csv_checksum,
            )


if __name__ == "__main__":
    unittest.main()
