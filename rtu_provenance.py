from __future__ import annotations

import hashlib
import json
import platform
import subprocess
from collections.abc import Iterable, Mapping
from datetime import datetime, timezone
from importlib import metadata
from pathlib import Path
from typing import Any


PROVENANCE_SCHEMA_VERSION = 1
HASH_CHUNK_SIZE = 8 * 1024 * 1024


def sha256_file(path: str | Path, *, chunk_size: int = HASH_CHUNK_SIZE) -> str:
    """Hash a file without loading it into memory."""
    if chunk_size <= 0:
        raise ValueError("chunk_size must be positive")

    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for chunk in iter(lambda: stream.read(chunk_size), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _normalize_sha256(value: str) -> str:
    normalized = value.strip().lower()
    if len(normalized) != 64 or any(char not in "0123456789abcdef" for char in normalized):
        raise ValueError("known_data_sha256 must be a 64-character hexadecimal SHA-256")
    return normalized


def _canonical_json_value(value: Any) -> Any:
    """Return a JSON-normalized copy and reject non-finite values."""
    encoded = json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )
    return json.loads(encoded)


def _utc_timestamp(value: datetime | None) -> str:
    moment = value or datetime.now(timezone.utc)
    if moment.tzinfo is None or moment.utcoffset() is None:
        raise ValueError("generated_at must be timezone-aware")
    return moment.astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def collect_git_state(repository_path: str | Path = ".") -> dict[str, Any]:
    """Collect commit and dirty state without failing outside a Git checkout."""
    repository = Path(repository_path).resolve()
    try:
        commit = subprocess.run(
            ["git", "-C", str(repository), "rev-parse", "HEAD"],
            check=True,
            capture_output=True,
            text=True,
            timeout=10,
        ).stdout.strip()
        status = subprocess.run(
            ["git", "-C", str(repository), "status", "--porcelain", "--untracked-files=normal"],
            check=True,
            capture_output=True,
            text=True,
            timeout=10,
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return {"available": False, "commit_sha": None, "dirty": None}

    return {
        "available": True,
        "commit_sha": commit or None,
        "dirty": bool(status.strip()),
    }


def collect_runtime_versions(
    packages: Iterable[str] | Mapping[str, str],
) -> dict[str, Any]:
    """Return Python and distribution versions, preserving missing packages as null."""
    if isinstance(packages, Mapping):
        requested = dict(packages)
    else:
        requested = {name: name for name in packages}

    versions: dict[str, str | None] = {}
    for label, distribution_name in sorted(requested.items()):
        if not isinstance(label, str) or not label:
            raise ValueError("runtime package labels must be non-empty strings")
        if not isinstance(distribution_name, str) or not distribution_name:
            raise ValueError("runtime distribution names must be non-empty strings")
        try:
            versions[label] = metadata.version(distribution_name)
        except metadata.PackageNotFoundError:
            versions[label] = None

    return {"python": platform.python_version(), "packages": versions}


def _display_path(path: Path, repository_path: Path) -> str:
    resolved = path.resolve()
    try:
        return resolved.relative_to(repository_path.resolve()).as_posix()
    except ValueError:
        # Do not leak a caller's absolute local path into a generated artifact.
        return resolved.name


def _code_identity(
    code_paths: Iterable[str | Path],
    *,
    repository_path: Path,
) -> tuple[str, list[dict[str, str]]]:
    records = [
        {
            "path": _display_path(Path(path), repository_path),
            "sha256": sha256_file(path),
        }
        for path in code_paths
    ]
    if not records:
        raise ValueError("code_paths must contain at least one generator file")
    records.sort(key=lambda item: item["path"])
    canonical = json.dumps(
        records,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest(), records


def _normalize_git_state(value: Mapping[str, Any]) -> dict[str, Any]:
    available = value.get("available")
    commit = value.get("commit_sha")
    dirty = value.get("dirty")
    if not isinstance(available, bool):
        raise ValueError("git_state.available must be boolean")
    if commit is not None and not isinstance(commit, str):
        raise ValueError("git_state.commit_sha must be a string or null")
    if dirty is not None and not isinstance(dirty, bool):
        raise ValueError("git_state.dirty must be boolean or null")
    if available and (not commit or dirty is None):
        raise ValueError("available git_state requires commit_sha and dirty")
    return {"available": available, "commit_sha": commit, "dirty": dirty}


def build_provenance(
    *,
    data_path: str | Path,
    code_paths: Iterable[str | Path],
    code_version: str,
    analysis_parameters: Mapping[str, Any],
    runtime_packages: Iterable[str] | Mapping[str, str],
    repository_path: str | Path | None = None,
    generated_at: datetime | None = None,
    known_data_sha256: str | None = None,
    git_state: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Build privacy-safe provenance for a generated analysis artifact.

    Passing ``known_data_sha256`` validates and reuses a hash already computed
    by the caller, so a large source file is not read a second time.
    """
    if not isinstance(code_version, str) or not code_version.strip():
        raise ValueError("code_version must be a non-empty string")

    source_path = Path(data_path)
    source_stat_before = source_path.stat()
    source_sha256 = (
        sha256_file(source_path)
        if known_data_sha256 is None
        else _normalize_sha256(known_data_sha256)
    )
    source_stat_after = source_path.stat()
    if (
        source_stat_before.st_size,
        source_stat_before.st_mtime_ns,
    ) != (
        source_stat_after.st_size,
        source_stat_after.st_mtime_ns,
    ):
        raise RuntimeError(f"source file changed while provenance was collected: {source_path.name}")

    repository = Path(repository_path or ".").resolve()
    code_sha256, code_files = _code_identity(code_paths, repository_path=repository)
    normalized_parameters = _canonical_json_value(dict(analysis_parameters))
    captured_git = collect_git_state(repository) if git_state is None else dict(git_state)

    return {
        "schema_version": PROVENANCE_SCHEMA_VERSION,
        "generated_at_utc": _utc_timestamp(generated_at),
        "git": _normalize_git_state(captured_git),
        "source": {
            "file_name": source_path.name,
            "size_bytes": source_stat_after.st_size,
            "sha256": source_sha256,
        },
        "generator": {
            "version": code_version.strip(),
            "code_sha256": code_sha256,
            "files": code_files,
        },
        "analysis_parameters": normalized_parameters,
        "runtime": collect_runtime_versions(runtime_packages),
    }
