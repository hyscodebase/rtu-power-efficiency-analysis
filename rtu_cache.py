from __future__ import annotations

import hashlib
import hmac
import json
from pathlib import Path
from typing import Any, Iterable, Mapping


FINGERPRINT_FORMAT_VERSION = 1
HASH_CHUNK_SIZE = 8 * 1024 * 1024


def sha256_file(path: str | Path) -> str:
    """Return a content hash without loading the whole file into memory."""
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for chunk in iter(lambda: stream.read(HASH_CHUNK_SIZE), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _canonical_json(value: Any) -> str:
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )


def build_cache_manifest(
    *,
    data_path: str | Path,
    analysis_config: Mapping[str, Any],
    required_cache_files: Iterable[str | Path],
    cache_schema_version: int,
    cache_code_version: str,
    documented_source_sha256: str,
) -> dict[str, Any]:
    """Build the deterministic manifest whose fingerprint gates cache reuse."""
    source_sha256 = documented_source_sha256.strip().lower()
    if len(source_sha256) != 64 or any(char not in "0123456789abcdef" for char in source_sha256):
        raise ValueError("documented_source_sha256 must be a 64-character hexadecimal SHA-256")

    path = Path(data_path)
    stat = path.stat()
    normalized_config = json.loads(_canonical_json(dict(analysis_config)))
    required_names = sorted(Path(item).as_posix() for item in required_cache_files)
    payload = {
        "fingerprint_format_version": FINGERPRINT_FORMAT_VERSION,
        "cache_schema_version": int(cache_schema_version),
        "cache_code_version": str(cache_code_version),
        "analysis_config": normalized_config,
        "required_cache_files": required_names,
        "documented_source_sha256": source_sha256,
        "raw_file_identity": {
            "name": path.name,
            "size_bytes": stat.st_size,
            "sha256": sha256_file(path),
        },
    }
    fingerprint = hashlib.sha256(_canonical_json(payload).encode("utf-8")).hexdigest()
    return {**payload, "cache_fingerprint": fingerprint}


def cache_files_are_current(
    *,
    meta_path: str | Path,
    required_cache_files: Iterable[str | Path],
    expected_manifest: Mapping[str, Any],
    force_rescan: bool = False,
) -> bool:
    """Return true only when every artifact exists and its fingerprint matches."""
    required_paths = tuple(Path(item) for item in required_cache_files)
    if force_rescan or not all(path.is_file() for path in required_paths):
        return False
    try:
        metadata = json.loads(Path(meta_path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return False

    actual = metadata.get("cache_fingerprint")
    expected = expected_manifest.get("cache_fingerprint")
    return isinstance(actual, str) and isinstance(expected, str) and hmac.compare_digest(actual, expected)
