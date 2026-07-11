#!/usr/bin/env bash
set -euo pipefail

REPO="${REPO:-hyscodebase/rtu-power-efficiency-analysis}"
TAG="${TAG:-dataset-v1.0}"
ASSET="rtu_data_full.csv.zip"
CSV="rtu_data_full.csv"

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT_DIR="$(cd "${SCRIPT_DIR}/.." && pwd)"
CHECKSUM_FILE="${ROOT_DIR}/data/rtu_data_full.csv.zip.sha256"

cd "${ROOT_DIR}"

if [[ ! -f "${ASSET}" ]]; then
  command -v gh >/dev/null 2>&1 || {
    echo "GitHub CLI (gh) is required: https://cli.github.com/" >&2
    exit 1
  }
  gh release download "${TAG}" \
    --repo "${REPO}" \
    --pattern "${ASSET}" \
    --dir "${ROOT_DIR}"
fi

python3 - "${ASSET}" "${CHECKSUM_FILE}" <<'PY'
from __future__ import annotations

import hashlib
import sys
from pathlib import Path

asset = Path(sys.argv[1])
checksum_file = Path(sys.argv[2])
expected = checksum_file.read_text(encoding="utf-8").split()[0]

digest = hashlib.sha256()
with asset.open("rb") as stream:
    for chunk in iter(lambda: stream.read(8 * 1024 * 1024), b""):
        digest.update(chunk)

actual = digest.hexdigest()
if actual != expected:
    raise SystemExit(f"SHA-256 mismatch: expected {expected}, got {actual}")
print(f"SHA-256 verified: {actual}")
PY

if [[ -f "${CSV}" ]]; then
  echo "Dataset already exists: ${ROOT_DIR}/${CSV}"
else
  unzip -n "${ASSET}" "${CSV}"
  echo "Dataset extracted: ${ROOT_DIR}/${CSV}"
fi
