#!/usr/bin/env bash
set -euo pipefail

REPO="${REPO:-hyscodebase/rtu-power-efficiency-analysis}"
TAG="${TAG:-dataset-v1.0}"
ASSET="rtu_data_full.csv.zip"
CSV="rtu_data_full.csv"

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT_DIR="$(cd "${SCRIPT_DIR}/.." && pwd)"
CHECKSUM_FILE="${ROOT_DIR}/data/rtu_data_full.csv.zip.sha256"
CSV_CHECKSUM_FILE="${ROOT_DIR}/data/rtu_data_full.csv.sha256"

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

python3 scripts/verify_dataset.py \
  --archive "${ASSET}" \
  --archive-checksum "${CHECKSUM_FILE}" \
  --csv "${CSV}" \
  --csv-checksum "${CSV_CHECKSUM_FILE}" \
  --member "${CSV}"
