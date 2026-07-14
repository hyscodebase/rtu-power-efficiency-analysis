#!/usr/bin/env python3
"""Evaluate repository structure, reproducibility metadata, and local artifacts."""

from __future__ import annotations

import argparse
import ast
import calendar
import csv
import hashlib
import json
import math
import re
import subprocess
import sys
import tomllib
import urllib.parse
import zipfile
from dataclasses import asdict, dataclass
from datetime import datetime
from html.parser import HTMLParser
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from rtu_schema import RTU_COLUMNS, RTU_SCHEMA_FINGERPRINT, rtu_schema_contract

BINARY_SUFFIXES = {".png", ".pdf", ".ttf", ".zip", ".pyc", ".DS_Store"}
EXPECTED_COLUMNS = list(RTU_COLUMNS)
EXPECTED_ANOMALY_COLUMNS = [
    "module(equipment)",
    "localtime",
    "local_datetime",
    "activePower",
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
EXPECTED_ANALYSIS_ARTIFACTS = (
    "anomaly_runs.csv",
    "monthly_anomaly_exposure.csv",
    "scored_15min_windows.csv",
    "top_risk_windows.csv",
    "top_relative_excess_windows.csv",
    "persistent_15min_episodes.csv",
    "daily_equipment_metrics.csv",
    "early_vs_late_30day.csv",
    "module_diagnostic_summary.csv",
    "anomaly_run_summary.csv",
    "meter_consistency_summary.csv",
)
IGNORED_LARGE_ANALYSIS_ARTIFACTS = {
    "anomaly_runs.csv",
    "scored_15min_windows.csv",
}
SENSITIVITY_COMPONENT_COLUMNS = (
    "load_z",
    "pf_z",
    "reactive_z",
    "current_imbalance_z",
    "voltage_imbalance_z",
    "i2_loss_z",
    "low_pf_exposure_score",
    "low_voltage_exposure_score",
)
SENSITIVITY_WEIGHT_COLUMNS = (
    "scenario_id",
    "scenario_type",
    "changed_component",
    "weight_multiplier",
    *(f"weight_{name}" for name in SENSITIVITY_COMPONENT_COLUMNS),
    "window_spearman_vs_baseline",
    "median_abs_normalized_rank_shift",
    "p95_abs_normalized_rank_shift",
    "top_k",
    "top_k_overlap_count",
    "top_k_jaccard_vs_baseline",
    "top_1pct_count",
    "top_1pct_overlap_count",
    "top_1pct_jaccard_vs_baseline",
    "risk_mean",
    "risk_std",
    "risk_min",
    "risk_max",
)
SENSITIVITY_DECISION_COLUMNS = (
    "scenario_id",
    "watch_quantile",
    "high_quantile",
    "watch_threshold",
    "high_threshold",
    "watch_count",
    "high_count",
    "watch_overlap_count",
    "watch_jaccard_vs_baseline",
    "high_overlap_count",
    "high_jaccard_vs_baseline",
)
SENSITIVITY_EQUIPMENT_SCENARIO_COLUMNS = (
    "scenario_id",
    "equipment_alias",
    "tail_quantile",
    "tail_mean_score",
    "rank",
)
SENSITIVITY_EQUIPMENT_STABILITY_COLUMNS = (
    "equipment_alias",
    "scenario_count",
    "baseline_rank",
    "best_rank",
    "worst_rank",
    "rank_range",
    "mean_rank",
    "rank_std",
    "baseline_tail_mean_score",
    "min_tail_mean_score",
    "max_tail_mean_score",
)
EXPECTED_SENSITIVITY_ARTIFACTS = {
    "weight_scenario_summary.csv": SENSITIVITY_WEIGHT_COLUMNS,
    "decision_threshold_summary.csv": SENSITIVITY_DECISION_COLUMNS,
    "equipment_scenario_ranks.csv": SENSITIVITY_EQUIPMENT_SCENARIO_COLUMNS,
    "equipment_rank_stability.csv": SENSITIVITY_EQUIPMENT_STABILITY_COLUMNS,
    "SENSITIVITY_REPORT.md": None,
}
CHANGE_REPORT_MONTHLY_COLUMNS = (
    "equipment_alias",
    "month",
    "observed_days",
    "calendar_days",
    "date_coverage_ratio",
    "daily_valid_coverage_ratio",
    "monthly_all_coverage_ratio",
    "coverage_ratio",
    "month_complete",
    "eligible",
    "daily_valid_rows",
    "monthly_all_rows",
    "trailing_scope_rows",
    "active_power_mean_native",
    "pf_vi_weighted_pct",
    "risk_mean",
    "low_pf_exposure_pct",
    "low_voltage_exposure_pct",
    "low_pf_rows",
    "low_voltage_rows",
    "active_power_daily_median",
    "active_power_daily_mad",
    "pf_daily_median",
    "pf_daily_mad",
    "risk_daily_median",
    "risk_daily_mad",
    "low_pf_daily_median",
    "low_pf_daily_mad",
    "low_voltage_daily_median",
    "low_voltage_daily_mad",
)
CHANGE_REPORT_RELATIVE_COLUMNS = (
    "equipment_alias",
    "reference_month",
    "target_month",
    "metric",
    "change_kind",
    "metric_role",
    "robust_shift_basis",
    "reference_value",
    "target_value",
    "change_defined",
    "change_value",
    "direction",
    "robust_shift",
    "practical_threshold",
    "magnitude_exceeded",
    "comparison_eligible",
    "provisional",
    "screen_level",
    "fleet_median_change",
    "fleet_same_direction_fraction",
)
CHANGE_REPORT_REVIEW_COLUMNS = (
    "equipment_alias",
    "reference_month",
    "target_month",
    "provisional",
    "target_coverage_ratio",
    "screen_level",
    "priority_metric_count",
    "review_metric_count",
    "flagged_metrics",
)
EXPECTED_CHANGE_REPORT_ARTIFACTS = {
    "monthly_equipment_diagnostics.csv": CHANGE_REPORT_MONTHLY_COLUMNS,
    "monthly_relative_changes.csv": CHANGE_REPORT_RELATIVE_COLUMNS,
    "latest_equipment_review.csv": CHANGE_REPORT_REVIEW_COLUMNS,
    "MONTHLY_CHANGE_REPORT.md": None,
}
CHANGE_REPORT_DAILY_INPUT_COLUMNS = (
    "module(equipment)",
    "date",
    "rows",
    "active_power_sum",
    "pf_sum",
    "low_pf_rows",
    "low_voltage_rows",
    "risk_mean",
    "relative_excess_active_power_time_native_hours",
    "active_power_mean",
    "pf_vi_weighted_pct",
    "low_pf_exposure_pct",
    "low_voltage_exposure_pct",
)
CHANGE_REPORT_MONTHLY_INPUT_COLUMNS = (
    "module(equipment)",
    "month",
    "total_rows",
    "low_pf_rows",
    "low_voltage_rows",
    "low_pf_exposure_pct",
    "low_voltage_exposure_pct",
)


@dataclass
class Result:
    status: str
    name: str
    detail: str


class Evaluation:
    def __init__(self) -> None:
        self.results: list[Result] = []

    def add(self, status: str, name: str, detail: str) -> None:
        self.results.append(Result(status, name, detail))

    def check(self, name: str, function) -> None:
        try:
            detail = function()
        except Exception as exc:  # Keep evaluating independent areas.
            self.add("FAIL", name, f"{type(exc).__name__}: {exc}")
        else:
            self.add("PASS", name, str(detail))

    def warn(self, name: str, detail: str) -> None:
        self.add("WARN", name, detail)

    @property
    def failed(self) -> bool:
        return any(result.status == "FAIL" for result in self.results)


def run(*args: str) -> str:
    return subprocess.run(
        args,
        cwd=ROOT,
        check=True,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    ).stdout.strip()


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(8 * 1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def csv_artifact_record(path: Path) -> dict[str, object]:
    """Hash one CSV and count data rows without loading private row content."""

    digest = hashlib.sha256()
    size_bytes = 0
    line_count = 0
    last_byte = b""
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(8 * 1024 * 1024), b""):
            digest.update(block)
            size_bytes += len(block)
            line_count += block.count(b"\n")
            last_byte = block[-1:]
    if size_bytes and last_byte != b"\n":
        line_count += 1
    return {
        "path": path.name,
        "rows": max(line_count - 1, 0),
        "bytes": size_bytes,
        "sha256": digest.hexdigest(),
    }


def project_files() -> list[Path]:
    output = run("git", "ls-files", "--cached", "--others", "--exclude-standard", "-z")
    return sorted(ROOT / name for name in output.split("\0") if name)


def tracked_files() -> list[Path]:
    output = run("git", "ls-files", "-z")
    return sorted(ROOT / name for name in output.split("\0") if name)


def relative(path: Path) -> str:
    return path.relative_to(ROOT).as_posix()


def check_inventory(files: list[Path]) -> str:
    missing = [relative(path) for path in files if not path.is_file()]
    if missing:
        raise AssertionError(f"Git inventory contains missing paths: {missing}")
    return f"{len(files)} non-ignored files inspected"


def check_required_files() -> str:
    required = [
        ".codex/config.toml",
        ".github/workflows/quality.yml",
        "AGENTS.md",
        "GOAL.md",
        "PROJECT_AUDIT.md",
        "README.md",
        "DATASET.md",
        "requirements.txt",
        "rtu_eda.py",
        "rtu_cache.py",
        "rtu_change_report.py",
        "rtu_efficiency.py",
        "rtu_efficiency_analysis.py",
        "rtu_efficiency_scan.py",
        "rtu_provenance.py",
        "rtu_schema.py",
        "rtu_sensitivity.py",
        "rtu_units.py",
        "RTU_DATA_EDA.ipynb",
        "RTU_Power_Efficiency_Analysis.ipynb",
        "scripts/download_dataset.sh",
        "scripts/verify_dataset.py",
        "tests/test_dataset_verifier.py",
        "tests/test_rtu_cache.py",
        "tests/test_rtu_change_report.py",
        "tests/test_project_evaluator.py",
        "tests/test_rtu_eda_aggregation.py",
        "tests/test_rtu_eda_notebook.py",
        "tests/test_ebook_pipeline.py",
        "tests/test_rtu_efficiency.py",
        "tests/test_rtu_efficiency_analysis.py",
        "tests/test_rtu_efficiency_scan.py",
        "tests/test_rtu_anomaly_stream.py",
        "tests/test_rtu_provenance.py",
        "tests/test_rtu_schema.py",
        "tests/test_rtu_sensitivity.py",
        "tests/test_rtu_units.py",
        "tests/test_time_contract.py",
        "data/rtu_data_full.csv.sha256",
        "data/rtu_data_full.csv.zip.sha256",
        "rtu_efficiency_outputs/analysis_metadata.json",
        "rtu_sensitivity_outputs/SENSITIVITY_REPORT.md",
        "rtu_sensitivity_outputs/decision_threshold_summary.csv",
        "rtu_sensitivity_outputs/equipment_rank_stability.csv",
        "rtu_sensitivity_outputs/equipment_scenario_ranks.csv",
        "rtu_sensitivity_outputs/sensitivity_metadata.json",
        "rtu_sensitivity_outputs/weight_scenario_summary.csv",
        "ebook_archive/RTU_Energy_Analytics_A_to_Z/manifest.json",
        "ebook_archive/RTU_Energy_Analytics_A_to_Z/qa/audit_render.py",
        "ebook_archive/RTU_Energy_Analytics_A_to_Z/qa/render_pdf_pages.swift",
        "ebook_archive/RTU_Energy_Analytics_A_to_Z/sources/build_ebook.py",
        "dashboard/.openai/hosting.json",
        "dashboard/README.md",
        "dashboard/app/Dashboard.tsx",
        "dashboard/app/data/dashboard-data.json",
        "dashboard/app/globals.css",
        "dashboard/app/layout.tsx",
        "dashboard/app/page.tsx",
        "dashboard/package-lock.json",
        "dashboard/package.json",
        "dashboard/scripts/sync-dashboard-data.mjs",
        "dashboard/tests/dashboard.test.mjs",
        "dashboard/worker/index.ts",
    ]
    missing = [name for name in required if not (ROOT / name).is_file()]
    if missing:
        raise AssertionError(f"missing: {missing}")
    return f"{len(required)} required workflow files present"


def check_goal_config() -> str:
    config = tomllib.loads((ROOT / ".codex/config.toml").read_text(encoding="utf-8"))
    if config.get("features", {}).get("goals") is not True:
        raise AssertionError("[features].goals must be true")
    return "project goals explicitly enabled"


def _workflow_run_scripts(workflow_text: str) -> list[str]:
    """Extract inline and block run scripts from the repository's simple YAML."""
    lines = workflow_text.splitlines()
    scripts: list[str] = []
    index = 0
    while index < len(lines):
        match = re.match(r"^(?P<indent>\s*)run:\s*(?P<value>.*?)\s*$", lines[index])
        if match is None:
            index += 1
            continue
        base_indent = len(match.group("indent"))
        value = match.group("value")
        if value.startswith(("|", ">")):
            block: list[str] = []
            index += 1
            while index < len(lines):
                candidate = lines[index]
                if not candidate.strip():
                    block.append("")
                    index += 1
                    continue
                candidate_indent = len(candidate) - len(candidate.lstrip())
                if candidate_indent <= base_indent:
                    break
                block.append(candidate.strip())
                index += 1
            scripts.append("\n".join(block))
            continue
        scripts.append(value.strip())
        index += 1
    return scripts


def check_ci_workflow() -> str:
    workflow = ROOT / ".github/workflows/quality.yml"
    text = workflow.read_text(encoding="utf-8")
    run_scripts = _workflow_run_scripts(text)
    run_text = "\n".join(run_scripts)
    required_document_fragments = (
        "pull_request:",
        "workflow_dispatch:",
        "permissions:\n  contents: read",
        "persist-credentials: false",
        "if: ${{ github.event.repository.private != true }}",
        "uses: actions/checkout@08eba0b27e820071cde6df949e0beb9ba4906955",
        "uses: actions/setup-python@a26af69be951a213d495a4c3e4e4022e16d87065",
        "uses: actions/setup-node@49933ea5288caeca8642d1e84afbd3f7d6820020",
        "cache-dependency-path: dashboard/package-lock.json",
        "working-directory: dashboard",
        "working-directory: ebook_archive/RTU_Energy_Analytics_A_to_Z",
    )
    required_run_fragments = (
        "python -m unittest discover -s tests -v",
        "python scripts/evaluate_project.py",
        "python -m pip check",
        "python -m compileall -q",
        "bash -n scripts/download_dataset.sh",
        "rtu_change_report.py",
        "rtu_schema.py",
        "ebook_archive/RTU_Energy_Analytics_A_to_Z/sources",
        "ebook_archive/RTU_Energy_Analytics_A_to_Z/qa",
        "npm ci",
        "npm audit --audit-level=high",
        "npm run check-data",
        "npx tsc --noEmit",
        "npm run lint",
        "npm test",
        "python sources/build_ebook.py --verify",
        "exit 1",
    )
    missing = [
        fragment
        for fragment in required_document_fragments
        if fragment not in text
    ] + [
        fragment
        for fragment in required_run_fragments
        if fragment not in run_text
    ]
    if missing:
        raise AssertionError(f"CI workflow is missing required checks: {missing}")
    if "pull_request_target:" in text or "${{ secrets." in text:
        raise AssertionError("CI workflow must not use privileged events or secret contexts")
    if re.search(r"^\s+[A-Za-z][A-Za-z0-9_-]*:\s*write\s*(?:#.*)?$", text, re.MULTILINE):
        raise AssertionError("CI workflow must not request write permissions")
    action_references = re.findall(r"^\s*uses:\s*([^\s#]+)", text, re.MULTILINE)
    mutable_actions = [
        reference
        for reference in action_references
        if not reference.startswith("./")
        and re.fullmatch(r"[^@\s]+@[0-9a-f]{40}", reference) is None
    ]
    if mutable_actions:
        raise AssertionError(f"CI actions must use immutable commit SHAs: {mutable_actions}")

    allowed_download_syntax = "bash -n scripts/download_dataset.sh"
    unsafe_download_lines = [
        line.strip()
        for script in run_scripts
        for line in script.splitlines()
        if "scripts/download_dataset.sh" in line
        and line.strip() != allowed_download_syntax
    ]
    forbidden_run_fragments = (
        "evaluate_project.py --full",
        "rtu_data_full.csv",
    )
    if unsafe_download_lines or any(fragment in run_text for fragment in forbidden_run_fragments):
        raise AssertionError("CI workflow must not download or require private raw telemetry")
    return (
        "read-only pull request workflow keeps checkout credentials ephemeral, checks all Python sources, "
        "dashboard TypeScript/lint/build/tests and ebook bindings without raw data, and fails closed on PUBLIC visibility"
    )


def check_json(files: list[Path]) -> str:
    targets = [path for path in files if path.suffix in {".json", ".ipynb"}]
    for path in targets:
        json.loads(path.read_text(encoding="utf-8"))
    return f"{len(targets)} JSON/Notebook files parse"


def check_notebooks(files: list[Path]) -> str:
    notebooks = [path for path in files if path.suffix == ".ipynb"]
    summaries = []
    for path in notebooks:
        notebook = json.loads(path.read_text(encoding="utf-8"))
        if notebook.get("nbformat", 0) < 4 or not isinstance(notebook.get("cells"), list):
            raise AssertionError(f"invalid notebook structure: {relative(path)}")
        errors = []
        code_cells = 0
        executed = 0
        for index, cell in enumerate(notebook["cells"]):
            if cell.get("cell_type") != "code":
                continue
            code_cells += 1
            executed += cell.get("execution_count") is not None
            for output in cell.get("outputs", []):
                if output.get("output_type") == "error":
                    errors.append(f"cell {index}: {output.get('ename')}: {output.get('evalue')}")
        if errors:
            raise AssertionError(f"{relative(path)} stores errors: {errors}")
        summaries.append(f"{path.name} {executed}/{code_cells} executed")
    return "; ".join(summaries)


def check_python(files: list[Path]) -> str:
    targets = [path for path in files if path.suffix == ".py"]
    for path in targets:
        compile(path.read_text(encoding="utf-8"), str(path), "exec")
    return f"{len(targets)} Python files compile"


def check_shell(files: list[Path]) -> str:
    targets = [path for path in files if path.suffix == ".sh"]
    for path in targets:
        run("bash", "-n", str(path))
    return f"{len(targets)} shell files parse"


def check_tests() -> str:
    output = run(sys.executable, "-m", "unittest", "discover", "-s", "tests", "-v")
    # unittest writes its normal progress to stderr, so a successful return code
    # is authoritative even when captured stdout is empty.
    return "unit and regression tests pass" + (f": {output}" if output else "")


def check_markdown_links(files: list[Path]) -> str:
    targets = [path for path in files if path.suffix.lower() == ".md"]
    missing: list[str] = []
    pattern = re.compile(r"!?\[[^\]]*\]\(([^)]+)\)")
    for path in targets:
        text = path.read_text(encoding="utf-8")
        for raw_target in pattern.findall(text):
            target = raw_target.strip().strip("<>")
            if not target or target.startswith(("#", "http://", "https://", "mailto:", "data:")):
                continue
            # Remove an optional Markdown title and URL fragment.
            target = target.split(' "', 1)[0].split(" '", 1)[0]
            target = urllib.parse.unquote(target.split("#", 1)[0].split("?", 1)[0])
            if not target:
                continue
            resolved = (path.parent / target).resolve()
            if not resolved.exists():
                missing.append(f"{relative(path)} -> {target}")
    if missing:
        raise AssertionError("missing local links: " + ", ".join(missing[:20]))
    return f"local links in {len(targets)} Markdown files resolve"


def check_secret_hygiene(files: list[Path]) -> str:
    patterns = [
        re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----"),
        re.compile(r"\bsk-[A-Za-z0-9_-]{20,}\b"),
        re.compile(r"\bsk_live_[A-Za-z0-9]{16,}\b"),
        re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}\b"),
        re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}\b"),
        re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
        re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b"),
        re.compile(r"\bxox[baprs]-[0-9A-Za-z-]{20,}\b"),
    ]
    hits: list[str] = []
    scanned = 0
    for path in files:
        if path.suffix.lower() in BINARY_SUFFIXES:
            continue
        if path.stat().st_size > 5 * 1024 * 1024:
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        scanned += 1
        if any(pattern.search(text) for pattern in patterns):
            hits.append(relative(path))
    if hits:
        raise AssertionError(f"credential-like material in: {hits}")
    return f"{scanned} small text files scanned; no credential signatures"


def check_git_hygiene(tracked: list[Path]) -> str:
    bad = []
    private_generated_stems = {
        "sample_rows",
        "hourly_summary",
        "balanced_sample",
        "row_level_anomalies",
        "anomaly_runs",
        "window_15min",
        "scored_15min_windows",
    }
    for path in tracked:
        name = relative(path)
        parts = path.relative_to(ROOT).parts
        if (
            path.name == ".DS_Store"
            or ".idea" in parts
            or "__pycache__" in parts
            or name in {"rtu_data_full.csv", "rtu_data_full.csv.zip"}
            or path.suffix == ".pyc"
        ):
            bad.append(name)
        if (
            path.suffix == ".csv"
            and re.sub(r" \d+$", "", path.stem) in private_generated_stems
        ):
            bad.append(f"{name} (private row-level artifact)")
        if path.stat().st_size > 100 * 1024 * 1024:
            bad.append(f"{name} (>100 MiB)")
    if bad:
        raise AssertionError(f"tracked local/large artifacts: {bad}")

    staged = {
        name
        for name in run(
            "git", "diff", "--cached", "--name-only", "--diff-filter=ACMR", "-z"
        ).split("\0")
        if name
    }
    audit_text = (ROOT / "PROJECT_AUDIT.md").read_text(encoding="utf-8")
    security_decision_blocked = "| SEC-001 | P0 | BLOCKED |" in audit_text
    private_output_staged = sorted(
        name
        for name in staged
        if name == "dashboard/app/data/dashboard-data.json"
        or name.startswith("rtu_sensitivity_outputs/")
    )
    if security_decision_blocked and private_output_staged:
        raise AssertionError(
            "privacy-sensitive outputs are staged while SEC-001 is BLOCKED: "
            + ", ".join(private_output_staged)
        )

    conflict_variants = (
        "rtu_data_full 2.csv",
        "rtu_data_full 2.csv.zip",
        "eda_outputs/sample_rows 2.csv",
        "eda_outputs/hourly_summary 2.csv",
        "rtu_efficiency_outputs/balanced_sample 2.csv",
        "rtu_efficiency_outputs/row_level_anomalies 2.csv",
        "rtu_efficiency_outputs/anomaly_runs 2.csv",
        "rtu_efficiency_outputs/window_15min 2.csv",
        "rtu_efficiency_outputs/scored_15min_windows 2.csv",
        "rtu_efficiency_outputs/analysis_metadata 2.json",
        "rtu_efficiency_outputs/figures/03_meter_consistency 2.png",
        "eda_outputs/eda_metadata 2.json",
        "eda_outputs/active_power_distribution 2.png",
        "rtu_sensitivity_outputs/weight_scenario_summary 2.csv",
        "rtu_sensitivity_outputs/sensitivity_metadata 2.json",
        "rtu_sensitivity_outputs/SENSITIVITY_REPORT 2.md",
        "dashboard/app/data/dashboard-data 2.json",
    )
    for variant in conflict_variants:
        ignored = subprocess.run(
            ["git", "check-ignore", "--quiet", variant],
            cwd=ROOT,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        if ignored.returncode != 0:
            raise AssertionError(
                f"Finder/iCloud conflict copy can bypass Git hygiene: {variant}"
            )
    return (
        f"{len(tracked)} tracked files exclude raw data and local noise; "
        "numeric conflict-copy suffixes remain ignored"
    )


def check_dataset_contract() -> str:
    checksum_text = (ROOT / "data/rtu_data_full.csv.zip.sha256").read_text(encoding="utf-8")
    expected_sha = checksum_text.split()[0]
    if not re.fullmatch(r"[0-9a-f]{64}", expected_sha):
        raise AssertionError("invalid SHA-256 file")
    csv_checksum_text = (ROOT / "data/rtu_data_full.csv.sha256").read_text(encoding="utf-8")
    expected_csv_sha = csv_checksum_text.split()[0]
    if not re.fullmatch(r"[0-9a-f]{64}", expected_csv_sha):
        raise AssertionError("invalid CSV SHA-256 file")
    for name in ["DATASET.md", "docs/releases/dataset-v1.0.md"]:
        document = (ROOT / name).read_text(encoding="utf-8")
        if expected_sha not in document or expected_csv_sha not in document:
            raise AssertionError(f"ZIP/CSV checksum differs in {name}")
    metadata = json.loads((ROOT / "eda_outputs/eda_metadata.json").read_text(encoding="utf-8"))
    detailed = json.loads((ROOT / "rtu_efficiency_outputs/scan_metadata.json").read_text(encoding="utf-8"))
    expected = (33_696_013, 19, 13)
    observed = (metadata.get("total_rows"), metadata.get("column_count"), metadata.get("module_count"))
    if observed != expected:
        raise AssertionError(f"EDA metadata {observed} != {expected}")
    if (detailed.get("rows"), detailed.get("columns"), len(detailed.get("module_counts", {}))) != expected:
        raise AssertionError("detailed scan metadata disagrees with dataset contract")
    for label, artifact in (("EDA", metadata), ("detailed", detailed)):
        source_sha = artifact.get("provenance", {}).get("source", {}).get("sha256")
        if source_sha != expected_csv_sha:
            raise AssertionError(f"{label} provenance differs from committed CSV checksum")
    return (
        "rows/columns/modules and ZIP/CSV checksum references agree; "
        f"ZIP SHA {expected_sha[:12]}..., CSV SHA {expected_csv_sha[:12]}..."
    )


def check_raw_schema_contract() -> str:
    """Bind one exact raw CSV schema to acquisition, both readers, and metadata."""

    contract = rtu_schema_contract()
    if contract.get("schema_version") != 1 or (
        contract.get("schema_fingerprint") != RTU_SCHEMA_FINGERPRINT
    ):
        raise AssertionError("raw schema version/fingerprint differs")
    if contract.get("columns") != EXPECTED_COLUMNS:
        raise AssertionError("raw schema columns differ from the dataset contract")
    if contract.get("later_rows") != "wide_parse_validate_then_normalize_each_chunk":
        raise AssertionError("raw schema does not validate every full-scan chunk")
    reader_contract = contract.get("pandas_reader", {})
    if not (
        reader_contract.get("engine") == "python"
        and reader_contract.get("skip_blank_lines") is False
        and reader_contract.get("on_bad_lines") == "error"
    ):
        raise AssertionError("raw pandas reader is not fail-closed")

    expected_preflight = {
        "schema_version": 1,
        "schema_fingerprint": RTU_SCHEMA_FINGERPRINT,
        "columns": EXPECTED_COLUMNS,
        "sampled_rows": 4_096,
        "header_policy": "exact_order_no_missing_no_extra",
    }
    metadata_paths = (
        ROOT / "eda_outputs/eda_metadata.json",
        ROOT / "rtu_efficiency_outputs/scan_metadata.json",
    )
    for path in metadata_paths:
        metadata = json.loads(path.read_text(encoding="utf-8"))
        if metadata.get("raw_schema_preflight") != expected_preflight:
            raise AssertionError(f"raw schema preflight differs in {relative(path)}")
        parameters = metadata.get("provenance", {}).get("analysis_parameters", {})
        if parameters.get("raw_schema") != contract:
            raise AssertionError(f"raw schema provenance differs in {relative(path)}")

    eda_source = (ROOT / "rtu_eda.py").read_text(encoding="utf-8")
    if not (
        "preflight_rtu_csv(DATA_PATH)" in eda_source
        and eda_source.index("preflight_rtu_csv(DATA_PATH)")
        < eda_source.index("sha256_file(DATA_PATH)")
    ):
        raise AssertionError("EDA must preflight the schema before hashing/full scan")
    if not all(
        fragment in eda_source
        for fragment in (
            "build_pandas_read_csv_options()",
            "validate_and_normalize_rtu_frame(",
        )
    ):
        raise AssertionError("EDA bypasses full-chunk schema validation")
    scanner_source = (ROOT / "rtu_efficiency_scan.py").read_text(encoding="utf-8")
    if not all(
        fragment in scanner_source
        for fragment in (
            "schema_report = preflight_rtu_csv(paths.data_path)",
            "build_pandas_read_csv_options()",
            "validate_and_normalize_rtu_frame(",
        )
    ):
        raise AssertionError("detailed scanner does not preflight the raw schema")
    verifier_source = (ROOT / "scripts/verify_dataset.py").read_text(encoding="utf-8")
    if not all(
        fragment in verifier_source
        for fragment in ("preflight_rtu_csv_stream", "preflight_rtu_csv(path)")
    ):
        raise AssertionError("dataset acquisition does not reject schema drift")
    notebook = json.loads(
        (ROOT / "RTU_Power_Efficiency_Analysis.ipynb").read_text(encoding="utf-8")
    )
    notebook_source = "\n".join(
        "".join(cell.get("source", []))
        for cell in notebook["cells"]
        if cell.get("cell_type") == "code"
    )
    if "schema_report = preflight_rtu_csv(DATA_PATH)" not in notebook_source:
        raise AssertionError("detailed Notebook bypasses the shared raw schema preflight")
    return (
        f"schema v1 {RTU_SCHEMA_FINGERPRINT[:12]}... enforces exact 19-column order, "
        "bounded preflight, and wide-parse validation before every chunk normalization"
    )


def check_basic_eda_semantics() -> str:
    metadata = json.loads(
        (ROOT / "eda_outputs/eda_metadata.json").read_text(encoding="utf-8")
    )
    sampling = metadata.get("sampling")
    if not isinstance(sampling, dict):
        raise AssertionError("EDA metadata is missing the sampling contract")

    expected_sampling = {
        "method": "splitmix64_priority_v1",
        "capacity_rows": 170_000,
        "seed": 42,
        "chunk_boundary_invariant": True,
    }
    for name, expected in expected_sampling.items():
        observed = sampling.get(name)
        if name == "chunk_boundary_invariant":
            matches = observed is True
        elif isinstance(expected, int):
            matches = (
                isinstance(observed, int)
                and not isinstance(observed, bool)
                and observed == expected
            )
        else:
            matches = observed == expected
        if not matches:
            raise AssertionError(
                f"EDA sampling {name} {observed!r} != {expected!r}"
            )

    sample_rows = metadata.get("sample_rows")
    capacity = sampling["capacity_rows"]
    if (
        not isinstance(sample_rows, int)
        or isinstance(sample_rows, bool)
        or sample_rows < 0
        or sample_rows > capacity
    ):
        raise AssertionError(
            f"EDA sample_rows must be an integer in [0, {capacity}], got {sample_rows!r}"
        )

    hourly_path = ROOT / "eda_outputs/hourly_summary.csv"
    with hourly_path.open(encoding="utf-8", newline="") as stream:
        header = next(csv.reader(stream), [])
    expected_header = [
        "module(equipment)",
        "hour",
        "rows",
        "activePower_sum",
        "activePower_mean",
        "currentR_mean",
        "currentS_mean",
        "currentT_mean",
        "activePower_mean_weighted",
    ]
    if header != expected_header:
        raise AssertionError(
            "hourly_summary.csv public schema differs; "
            f"expected {expected_header}, got {header}"
        )

    return (
        f"bounded {sampling['method']} sampling ({sample_rows}/{capacity} rows) "
        "and hourly public schema agree"
    )


def _validate_provenance(
    *,
    label: str,
    provenance: object,
    expected_code_paths: set[str],
    expected_code_version: str,
    expected_analysis_parameters: object,
) -> str:
    if not isinstance(provenance, dict) or provenance.get("schema_version") != 1:
        raise AssertionError(f"{label} provenance must use schema v1")

    generated_at = provenance.get("generated_at_utc")
    if not isinstance(generated_at, str) or not generated_at.endswith("Z"):
        raise AssertionError(f"{label} provenance generated_at_utc is not UTC")
    try:
        parsed_generated_at = datetime.fromisoformat(generated_at.replace("Z", "+00:00"))
    except ValueError as exc:
        raise AssertionError(f"{label} provenance generated_at_utc is invalid") from exc
    if parsed_generated_at.utcoffset() is None:
        raise AssertionError(f"{label} provenance generated_at_utc lacks an offset")

    git_state = provenance.get("git")
    if not isinstance(git_state, dict) or git_state.get("available") is not True:
        raise AssertionError(f"{label} provenance must record an available Git checkout")
    current_commit = run("git", "rev-parse", "HEAD")
    recorded_commit = git_state.get("commit_sha")
    dirty = git_state.get("dirty")
    if not isinstance(recorded_commit, str) or not re.fullmatch(r"[0-9a-f]{40,64}", recorded_commit):
        raise AssertionError(f"{label} provenance Git commit is invalid")
    if not isinstance(dirty, bool):
        raise AssertionError(f"{label} provenance Git dirty state must be boolean")
    if dirty:
        ancestry = subprocess.run(
            ["git", "merge-base", "--is-ancestor", recorded_commit, current_commit],
            cwd=ROOT,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        if ancestry.returncode != 0:
            raise AssertionError(
                f"{label} provenance dirty base commit is not an ancestor of HEAD"
            )
    elif recorded_commit != current_commit:
        raise AssertionError(f"{label} clean provenance Git commit differs from HEAD")

    source = provenance.get("source")
    if not isinstance(source, dict) or set(source) != {"file_name", "size_bytes", "sha256"}:
        raise AssertionError(f"{label} provenance source identity is incomplete")
    if source.get("file_name") != "rtu_data_full.csv":
        raise AssertionError(f"{label} provenance source name differs")
    if not isinstance(source.get("size_bytes"), int) or source["size_bytes"] <= 0:
        raise AssertionError(f"{label} provenance source byte size is invalid")
    if not re.fullmatch(r"[0-9a-f]{64}", str(source.get("sha256", ""))):
        raise AssertionError(f"{label} provenance source SHA-256 is invalid")

    generator = provenance.get("generator")
    if not isinstance(generator, dict) or generator.get("version") != expected_code_version:
        raise AssertionError(f"{label} provenance generator version differs")
    code_files = generator.get("files")
    if not isinstance(code_files, list):
        raise AssertionError(f"{label} provenance code file list is missing")
    actual_code_paths = {record.get("path") for record in code_files if isinstance(record, dict)}
    if actual_code_paths != expected_code_paths or len(code_files) != len(expected_code_paths):
        raise AssertionError(f"{label} provenance code paths differ: {actual_code_paths}")
    canonical_records: list[dict[str, str]] = []
    for record in code_files:
        if not isinstance(record, dict) or set(record) != {"path", "sha256"}:
            raise AssertionError(f"{label} provenance contains an invalid code record")
        code_path = (ROOT / record["path"]).resolve()
        try:
            code_path.relative_to(ROOT.resolve())
        except ValueError as exc:
            raise AssertionError(f"{label} provenance code path escapes repository") from exc
        if not code_path.is_file() or sha256(code_path) != record["sha256"]:
            raise AssertionError(f"{label} provenance code hash is stale: {record['path']}")
        canonical_records.append({"path": record["path"], "sha256": record["sha256"]})
    canonical_records.sort(key=lambda item: item["path"])
    combined_code_sha = hashlib.sha256(
        json.dumps(
            canonical_records,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        ).encode("utf-8")
    ).hexdigest()
    if generator.get("code_sha256") != combined_code_sha:
        raise AssertionError(f"{label} provenance combined code hash differs")

    if provenance.get("analysis_parameters") != expected_analysis_parameters:
        raise AssertionError(f"{label} provenance analysis parameters differ")
    runtime = provenance.get("runtime")
    if not isinstance(runtime, dict) or not re.fullmatch(
        r"\d+\.\d+\.\d+", str(runtime.get("python", ""))
    ):
        raise AssertionError(f"{label} provenance Python version is missing")
    packages = runtime.get("packages")
    if not isinstance(packages, dict) or not packages or any(
        not isinstance(version, str) or not version for version in packages.values()
    ):
        raise AssertionError(f"{label} provenance package versions are incomplete")
    return str(source["sha256"])


def check_analysis_provenance() -> str:
    eda_metadata = json.loads(
        (ROOT / "eda_outputs/eda_metadata.json").read_text(encoding="utf-8")
    )
    if eda_metadata.get("metadata_schema_version") != 2:
        raise AssertionError("EDA metadata must use schema v2")
    eda_parameters = eda_metadata.get("provenance", {}).get("analysis_parameters")
    if not isinstance(eda_parameters, dict):
        raise AssertionError("EDA provenance analysis parameters are missing")
    expected_eda_keys = {
        "aggregation",
        "chunk_size_rows",
        "complete_period_min_fraction",
        "numeric_columns",
        "plot_dpi",
        "parse_dtypes",
        "quantiles",
        "raw_reader_options",
        "read_dtypes",
        "raw_schema",
        "required_columns",
        "sampling",
        "time_axes",
        "timestamp_anomaly_rows_cap",
    }
    if set(eda_parameters) != expected_eda_keys:
        raise AssertionError("EDA provenance analysis parameter coverage differs")
    eda_source_sha = _validate_provenance(
        label="EDA",
        provenance=eda_metadata.get("provenance"),
        expected_code_paths={"rtu_eda.py", "rtu_provenance.py", "rtu_schema.py"},
        expected_code_version="rtu-eda-v3",
        expected_analysis_parameters=eda_parameters,
    )

    detailed_metadata = json.loads(
        (ROOT / "rtu_efficiency_outputs/scan_metadata.json").read_text(encoding="utf-8")
    )
    manifest = detailed_metadata.get("cache_manifest")
    if not isinstance(manifest, dict) or not isinstance(manifest.get("analysis_config"), dict):
        raise AssertionError("detailed cache manifest analysis config is missing")
    detailed_source_sha = _validate_provenance(
        label="detailed analysis",
        provenance=detailed_metadata.get("provenance"),
        expected_code_paths={
            "rtu_cache.py",
            "rtu_efficiency.py",
            "rtu_efficiency_scan.py",
            "rtu_provenance.py",
            "rtu_schema.py",
            "rtu_units.py",
        },
        expected_code_version="rtu-efficiency-scan-module-cli-v2",
        expected_analysis_parameters=manifest["analysis_config"],
    )
    manifest_code_hashes = manifest["analysis_config"].get("analysis_code_sha256")
    provenance_files = detailed_metadata["provenance"]["generator"]["files"]
    provenance_code_hashes = {
        record["path"]: record["sha256"] for record in provenance_files
    }
    if manifest_code_hashes != provenance_code_hashes:
        raise AssertionError(
            "detailed manifest and post-scan provenance code hashes differ"
        )
    if eda_source_sha != detailed_source_sha:
        raise AssertionError("EDA and detailed analysis provenance source SHA-256 differ")
    if (
        eda_metadata["provenance"]["source"]["size_bytes"]
        != detailed_metadata["provenance"]["source"]["size_bytes"]
    ):
        raise AssertionError("EDA and detailed analysis provenance source byte sizes differ")
    return (
        "EDA and detailed outputs bind UTC generation time, Git, raw SHA, "
        "code hashes, parameters, and runtime versions"
    )


def check_csv_outputs(files: list[Path]) -> str:
    targets = [path for path in files if path.suffix == ".csv"]
    for path in targets:
        with path.open(encoding="utf-8", newline="") as stream:
            header = next(csv.reader(stream), [])
        # pandas correlation matrices intentionally store the row index in an
        # unnamed first column. Require a real schema without rejecting that
        # conventional leading cell.
        if not header or not any(column for column in header):
            raise AssertionError(f"invalid CSV header: {relative(path)}")
    return f"{len(targets)} non-ignored CSV outputs have headers"


def check_analysis_semantics() -> str:
    notebook = json.loads(
        (ROOT / "RTU_Power_Efficiency_Analysis.ipynb").read_text(encoding="utf-8")
    )
    source = "\n".join("".join(cell.get("source", [])) for cell in notebook["cells"])
    scanner_source = (ROOT / "rtu_efficiency_scan.py").read_text(encoding="utf-8")
    analysis_source = (ROOT / "rtu_efficiency_analysis.py").read_text(
        encoding="utf-8"
    )
    helper_import = re.search(
        r"from\s+rtu_efficiency\s+import\s*\((.*?)\)", scanner_source, re.DOTALL
    )
    if helper_import is None:
        raise AssertionError("detailed analysis must import reusable efficiency helpers")
    imported_helpers = set(re.findall(r"\b[A-Za-z_]\w*\b", helper_import.group(1)))
    required_helpers = {
        "LocaltimePowerIntegrationState",
        "update_localtime_power_integration",
    }
    if not required_helpers.issubset(imported_helpers):
        raise AssertionError(
            "detailed analysis is missing efficiency helper imports: "
            f"{sorted(required_helpers - imported_helpers)}"
        )
    for helper in (
        "LocaltimePowerIntegrationState()",
        "update_localtime_power_integration(",
    ):
        if helper not in scanner_source:
            raise AssertionError(f"shared scanner does not use {helper.rstrip('(')}")
    if "UNIT_CONFIG = UnitConfig()" not in source:
        raise AssertionError("detailed analysis must default to unconfirmed units")
    if "if unit_config.meter_integral_comparison_enabled:" not in analysis_source:
        raise AssertionError(
            "shared post-scan analysis must guard the meter/integral assertion"
        )
    if "assert_meter_integral_consistency(" not in analysis_source:
        raise AssertionError(
            "shared post-scan analysis is missing meter/integral validation"
        )

    summary_path = ROOT / "rtu_efficiency_outputs/module_diagnostic_summary.csv"
    with summary_path.open(encoding="utf-8", newline="") as stream:
        rows = list(csv.DictReader(stream))
    required = {
        "counter_energy_native_delta",
        "integrated_active_power_native_hours",
        "meter_integral_comparison_enabled",
    }
    columns = set(rows[0]) if rows else set()
    if not required.issubset(columns):
        raise AssertionError(f"native-unit summary columns missing: {sorted(required - columns)}")
    forbidden = {
        "counter_energy_wh",
        "counter_energy_kwh",
        "integrated_energy_wh",
        "integrated_energy_kwh",
        "relative_error_pct",
    }
    if forbidden & columns:
        raise AssertionError(f"unconfirmed output exposes SI comparison: {sorted(forbidden & columns)}")
    if not rows or any(row["meter_integral_comparison_enabled"] != "False" for row in rows):
        raise AssertionError("default generated summary must disable meter/integral comparison")

    metadata = json.loads(
        (ROOT / "rtu_efficiency_outputs/scan_metadata.json").read_text(encoding="utf-8")
    )
    expected_cache_code = "rtu-efficiency-scan-module-cli-v2"
    if metadata.get("cache_schema_version") != 9:
        raise AssertionError("detailed cache schema must be v9 after scanner extraction")
    if metadata.get("cache_code_version") != expected_cache_code:
        raise AssertionError("detailed cache code version differs from the N-1 integration contract")
    cache_manifest = metadata.get("cache_manifest")
    if not isinstance(cache_manifest, dict) or (
        cache_manifest.get("cache_schema_version"),
        cache_manifest.get("cache_code_version"),
    ) != (9, expected_cache_code):
        raise AssertionError("detailed cache manifest does not carry the v9 scanner contract")

    expected_power_integration = {
        "axis": "localtime",
        "method": "left_rectangle",
        "cadence_policy": "exact_only",
        "expected_interval_seconds": 5,
        "valid_intervals": 33_696_000,
        "excluded_intervals": 0,
    }
    power_integration = metadata.get("power_integration")
    if power_integration != expected_power_integration:
        raise AssertionError(
            "detailed power integration metadata differs from the exact v9 contract"
        )

    module_counts = metadata.get("module_counts")
    if not isinstance(module_counts, dict) or len(module_counts) != 13:
        raise AssertionError("detailed integration metadata must cover all 13 modules")
    rows_count = metadata.get("rows")
    if not isinstance(rows_count, int) or isinstance(rows_count, bool):
        raise AssertionError("detailed integration row count must be an integer")
    valid_intervals = power_integration["valid_intervals"]
    excluded_intervals = power_integration["excluded_intervals"]
    if valid_intervals + excluded_intervals != rows_count - len(module_counts):
        raise AssertionError("integration intervals must equal rows minus one initial point per module")

    module_energy = metadata.get("module_energy")
    if not isinstance(module_energy, dict) or len(module_energy) != 13:
        raise AssertionError("native-unit module metadata must cover all 13 modules")
    module_valid_intervals = 0
    module_excluded_intervals = 0
    for module, values in module_energy.items():
        if not {
            "counter_energy_native_delta",
            "integrated_active_power_native_hours",
            "integrated_interval_count",
            "excluded_interval_count",
        }.issubset(values):
            raise AssertionError(f"native-unit metadata missing for {module}")
        if any(name.endswith(("_wh", "_kwh")) for name in values):
            raise AssertionError(f"unconfirmed metadata contains SI-labelled values for {module}")
        if values["integrated_interval_count"] != 2_592_000:
            raise AssertionError(f"N-1 integrated interval count differs for {module}")
        if values["excluded_interval_count"] != 0:
            raise AssertionError(f"unexpected excluded integration intervals for {module}")
        module_valid_intervals += values["integrated_interval_count"]
        module_excluded_intervals += values["excluded_interval_count"]
    if (
        module_valid_intervals != valid_intervals
        or module_excluded_intervals != excluded_intervals
    ):
        raise AssertionError("per-module integration counts differ from root metadata")
    return (
        "default native-unit mode, guarded SI comparison, v9 shared scanner "
        "cache, and N-1 localtime integration agree"
    )


def check_explanation_unit_contract() -> str:
    """Keep case-study prose aligned with the default unconfirmed/native mode."""
    path = ROOT / "RTU_Power_Efficiency_Analysis_Explanation_Script.md"
    text = path.read_text(encoding="utf-8")
    forbidden_fragments = (
        "약 3,010.26W",
        "약 3kW",
        "`3,036.50W`",
        "`0Wh`",
        "상대 초과 에너지가 0Wh",
    )
    hits = [fragment for fragment in forbidden_fragments if fragment in text]
    if hits:
        raise AssertionError(
            "unconfirmed/native case-study prose promotes SI units: " + ", ".join(hits)
        )
    required_fragments = (
        "약 3,010.26 native unit",
        "약 3,000 native unit",
        "`3,036.50 native unit`",
        "`0 native-unit-hours`",
        "상대 초과 시간 누적값이 0 native-unit-hours",
    )
    missing = [fragment for fragment in required_fragments if fragment not in text]
    if missing:
        raise AssertionError(
            "case-study explanation is missing native-unit wording: " + ", ".join(missing)
        )
    return "case-study explanation keeps unconfirmed/native values out of W/kW/Wh claims"


def check_efficiency_scanner_architecture() -> str:
    """Keep the full CSV scan importable and the Notebook orchestration-only."""

    module_path = ROOT / "rtu_efficiency_scan.py"
    module_source = module_path.read_text(encoding="utf-8")
    required_symbols = (
        "class ThresholdConfig",
        "class ScanConfig",
        "class ScanPaths",
        "class ScanResult",
        "DEFAULT_SCAN_CONFIG",
        "def build_analysis_config(",
        "def expected_cache_manifest(",
        "def add_row_features(",
        "def scan_raw_csv(",
        "def load_or_scan(",
        "preflight_rtu_csv(paths.data_path)",
        "build_pandas_read_csv_options()",
        "validate_and_normalize_rtu_frame(",
        "def cli(",
        'if __name__ == "__main__":',
    )
    missing = [symbol for symbol in required_symbols if symbol not in module_source]
    if missing:
        raise AssertionError(f"scanner module API is incomplete: {missing}")

    forbidden_module_dependencies = (
        "import IPython",
        "from IPython",
        "import jupyter",
        "from jupyter",
        "import matplotlib",
        "from matplotlib",
        "import seaborn",
        "from seaborn",
        "get_ipython(",
        "exec(",
    )
    present = [
        dependency
        for dependency in forbidden_module_dependencies
        if dependency in module_source
    ]
    if present:
        raise AssertionError(f"scanner module has Notebook/UI dependencies: {present}")

    notebook = json.loads(
        (ROOT / "RTU_Power_Efficiency_Analysis.ipynb").read_text(encoding="utf-8")
    )
    notebook_source = "\n".join(
        "".join(cell.get("source", []))
        for cell in notebook["cells"]
        if cell.get("cell_type") == "code"
    )
    if "from rtu_efficiency_scan import" not in notebook_source:
        raise AssertionError("detailed Notebook must import the shared scanner module")
    if "load_or_scan(" not in notebook_source:
        raise AssertionError("detailed Notebook must invoke the shared scanner")
    if "schema_report = preflight_rtu_csv(DATA_PATH)" not in notebook_source:
        raise AssertionError("detailed Notebook must invoke the shared raw schema preflight")

    forbidden_notebook_implementation = (
        "def add_row_features(",
        "def expected_cache_manifest(",
        "def _scan_raw_csv(",
        "def scan_raw_csv(",
        "def load_or_scan(",
        "CACHE_ANALYSIS_CONFIG",
        "build_cache_manifest(",
        "build_provenance(",
        "StreamingAnomalyCsvSink(",
    )
    duplicated = [
        fragment
        for fragment in forbidden_notebook_implementation
        if fragment in notebook_source
    ]
    if duplicated:
        raise AssertionError(f"scanner implementation remains in Notebook: {duplicated}")
    return "typed scan/cache API and CLI are importable; Notebook only orchestrates them"


def check_efficiency_analysis_architecture() -> str:
    """Keep post-scan calculations typed, import-safe, and outside the Notebook."""

    module_path = ROOT / "rtu_efficiency_analysis.py"
    module_source = module_path.read_text(encoding="utf-8")
    tree = ast.parse(module_source, filename=str(module_path))
    classes = {
        node.name: node
        for node in tree.body
        if isinstance(node, ast.ClassDef)
    }
    functions = {
        node.name: node
        for node in tree.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
    }

    for class_name in ("AnalysisConfig", "EfficiencyAnalysisResult"):
        class_node = classes.get(class_name)
        if class_node is None:
            raise AssertionError(f"analysis module is missing {class_name}")
        frozen_dataclass = any(
            isinstance(decorator, ast.Call)
            and isinstance(decorator.func, ast.Name)
            and decorator.func.id == "dataclass"
            and any(
                keyword.arg == "frozen"
                and isinstance(keyword.value, ast.Constant)
                and keyword.value.value is True
                for keyword in decorator.keywords
            )
            for decorator in class_node.decorator_list
        )
        if not frozen_dataclass:
            raise AssertionError(f"{class_name} must be a frozen dataclass")
        if not any(isinstance(statement, ast.AnnAssign) for statement in class_node.body):
            raise AssertionError(f"{class_name} must expose annotated fields")

    required_functions = (
        "analyze_scan_result",
        "validate_analysis",
        "export_analysis_tables",
        "cli",
    )
    for function_name in required_functions:
        function_node = functions.get(function_name)
        if function_node is None:
            raise AssertionError(f"analysis module is missing {function_name}")
        arguments = (
            list(function_node.args.posonlyargs)
            + list(function_node.args.args)
            + list(function_node.args.kwonlyargs)
        )
        if any(argument.annotation is None for argument in arguments):
            raise AssertionError(f"{function_name} has untyped parameters")
        if function_node.args.vararg and function_node.args.vararg.annotation is None:
            raise AssertionError(f"{function_name} has an untyped variadic parameter")
        if function_node.args.kwarg and function_node.args.kwarg.annotation is None:
            raise AssertionError(f"{function_name} has untyped keyword parameters")
        if function_node.returns is None:
            raise AssertionError(f"{function_name} has no return annotation")

    required_module_symbols = (
        "ANALYSIS_SCHEMA_VERSION",
        "ANALYSIS_CODE_VERSION",
        "ANALYSIS_LOCK_NAME",
        "DEFAULT_ANALYSIS_CONFIG",
        "EXPORT_TABLE_FIELDS",
    )
    missing_symbols = [
        symbol for symbol in required_module_symbols if symbol not in module_source
    ]
    if missing_symbols:
        raise AssertionError(
            f"analysis module public contract is incomplete: {missing_symbols}"
        )

    forbidden_module_dependencies = (
        "import IPython",
        "from IPython",
        "import matplotlib",
        "from matplotlib",
        "import seaborn",
        "from seaborn",
        "get_ipython(",
        "exec(",
    )
    present_dependencies = [
        dependency
        for dependency in forbidden_module_dependencies
        if dependency in module_source
    ]
    if present_dependencies:
        raise AssertionError(
            "analysis module has Notebook/UI dependencies: "
            f"{present_dependencies}"
        )

    if 'if __name__ == "__main__":' not in module_source or (
        "raise SystemExit(cli())" not in module_source
    ):
        raise AssertionError("analysis module must expose a direct CLI entrypoint")

    required_transaction_contracts = (
        'ANALYSIS_LOCK_NAME = ".analysis.lock"',
        "def _analysis_output_lock(",
        "lock_path = output_dir / ANALYSIS_LOCK_NAME",
        "fcntl.flock(stream.fileno(), fcntl.LOCK_EX)",
        "with _analysis_output_lock(destination):",
        "metadata_path.unlink(missing_ok=True)",
    )
    missing_transaction_contracts = [
        fragment
        for fragment in required_transaction_contracts
        if fragment not in module_source
    ]
    if missing_transaction_contracts:
        raise AssertionError(
            "analysis export lock/commit contract is incomplete: "
            f"{missing_transaction_contracts}"
        )
    if ".scan.lock" in module_source:
        raise AssertionError("post-scan exports must not reuse the scan lock")
    if module_source.count('".analysis.lock"') != 1:
        raise AssertionError("analysis lock must have one canonical basename")

    export_source = ast.get_source_segment(
        module_source, functions["export_analysis_tables"]
    )
    if export_source is None:
        raise AssertionError("analysis export source is unavailable")
    unlink_position = export_source.find("metadata_path.unlink(missing_ok=True)")
    csv_position = export_source.find("_atomic_write_csv(")
    metadata_commit_position = export_source.find(
        "_atomic_write_json(metadata, metadata_path)"
    )
    if not (
        0 <= unlink_position < csv_position < metadata_commit_position
    ):
        raise AssertionError(
            "analysis export must remove stale metadata before CSV writes "
            "and commit metadata last"
        )

    lock_ignore_entry = "/rtu_efficiency_outputs/.analysis.lock"
    ignore_lines = {
        line.strip()
        for line in (ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()
    }
    if lock_ignore_entry not in ignore_lines:
        raise AssertionError(".analysis.lock must have an explicit ignore rule")
    ignore_check = subprocess.run(
        [
            "git",
            "check-ignore",
            "--quiet",
            "rtu_efficiency_outputs/.analysis.lock",
        ],
        cwd=ROOT,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    if ignore_check.returncode != 0:
        raise AssertionError("Git does not ignore .analysis.lock")

    cli_node = functions["cli"]
    summary_nodes = []
    for node in ast.walk(cli_node):
        if not isinstance(node, ast.Assign) or not isinstance(node.value, ast.Dict):
            continue
        if any(
            isinstance(target, ast.Name) and target.id == "summary"
            for target in node.targets
        ):
            summary_nodes.append(node.value)
    if len(summary_nodes) != 1:
        raise AssertionError("analysis CLI must build exactly one JSON summary object")
    summary_node = summary_nodes[0]
    if any(
        not isinstance(key, ast.Constant) or not isinstance(key.value, str)
        for key in summary_node.keys
    ):
        raise AssertionError("analysis CLI summary keys must be literal strings")
    summary_fields = tuple(key.value for key in summary_node.keys)
    expected_summary_fields = (
        "analysis_code_version",
        "analysis_schema_version",
        "analysis_table_rows",
        "analysis_tables",
        "data_source",
        "rows",
        "scan_cache_fingerprint",
        "valid_windows",
        "windows",
    )
    if summary_fields != expected_summary_fields:
        raise AssertionError(
            "analysis CLI JSON fields differ from the privacy-safe contract: "
            f"{summary_fields}"
        )
    if any(
        token in field.lower()
        for field in summary_fields
        for token in ("path", "module", "equipment")
    ):
        raise AssertionError("analysis CLI JSON exposes path or equipment fields")
    forbidden_summary_values = (
        "args.data_path",
        "args.output_dir",
        "paths.data_path",
        "paths.output_dir",
        "module_counts",
        "artifact_paths",
        "MODULE_COL",
    )
    rendered_values = [ast.unparse(value) for value in summary_node.values]
    leaked_values = [
        token
        for token in forbidden_summary_values
        if any(token in value for value in rendered_values)
    ]
    if leaked_values:
        raise AssertionError(
            f"analysis CLI JSON can expose private identifiers: {leaked_values}"
        )

    stdout_prints: list[ast.Call] = []
    for node in ast.walk(cli_node):
        if not (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "print"
        ):
            continue
        file_keywords = [keyword for keyword in node.keywords if keyword.arg == "file"]
        if not file_keywords:
            stdout_prints.append(node)
            continue
        if ast.unparse(file_keywords[0].value) != "sys.stderr":
            raise AssertionError("analysis CLI diagnostics must use stderr")
    if len(stdout_prints) != 1:
        raise AssertionError("analysis CLI must print exactly one stdout JSON object")
    stdout_expression = ast.unparse(stdout_prints[0])
    for fragment in (
        "json.dumps(summary",
        "sort_keys=True",
        "allow_nan=False",
    ):
        if fragment not in stdout_expression:
            raise AssertionError(
                f"analysis CLI stdout JSON contract is missing {fragment}"
            )

    validate_node = functions["validate_analysis"]
    guarded_meter_assertion = False
    for node in ast.walk(validate_node):
        if not isinstance(node, ast.If):
            continue
        if "meter_integral_comparison_enabled" not in ast.unparse(node.test):
            continue
        if any(
            isinstance(child, ast.Call)
            and (
                isinstance(child.func, ast.Name)
                and child.func.id == "assert_meter_integral_consistency"
            )
            for statement in node.body
            for child in ast.walk(statement)
        ):
            guarded_meter_assertion = True
            break
    if not guarded_meter_assertion:
        raise AssertionError(
            "validate_analysis must guard meter/integral validation by confirmed units"
        )

    required_source_contracts = (
        "build_monthly_anomaly_exposure(scan_result.windows)",
        'run_summary["source_matched_rows"]',
        'run_summary["source_cached_rows"]',
        'run_summary["source_truncated"]',
    )
    missing_contracts = [
        fragment
        for fragment in required_source_contracts
        if fragment not in module_source
    ]
    if missing_contracts:
        raise AssertionError(
            "analysis module is missing full-window/cache-scope contracts: "
            f"{missing_contracts}"
        )

    notebook = json.loads(
        (ROOT / "RTU_Power_Efficiency_Analysis.ipynb").read_text(
            encoding="utf-8"
        )
    )
    notebook_source = "\n".join(
        "".join(cell.get("source", []))
        for cell in notebook["cells"]
        if cell.get("cell_type") == "code"
    )
    required_notebook_wiring = (
        "from rtu_efficiency_analysis import",
        "analyze_scan_result(",
        "validate_analysis(",
        "export_analysis_tables(",
    )
    missing_wiring = [
        fragment
        for fragment in required_notebook_wiring
        if fragment not in notebook_source
    ]
    if missing_wiring:
        raise AssertionError(
            f"detailed Notebook analysis wiring is incomplete: {missing_wiring}"
        )

    forbidden_notebook_implementation = (
        "def extract_runs(",
        "def add_robust_z(",
        "def risk_reason(",
        "pd.qcut(",
        "component_weights =",
        'scored["diagnostic_risk_score"] =',
        'scored["expected_active_power_upper_native"]',
        'scored["low_pf_exposure_score"]',
        "risk_p95 = float(",
        "assert_meter_integral_consistency(",
        'run_summary["source_truncated"]',
        ".to_csv(",
    )
    duplicated = [
        fragment
        for fragment in forbidden_notebook_implementation
        if fragment in notebook_source
    ]
    if duplicated:
        raise AssertionError(
            f"post-scan implementation remains in Notebook: {duplicated}"
        )
    return (
        "typed config/result/analyze/validate/export/CLI API is import-safe; "
        "exclusive analysis lock and metadata-last commit are enforced; "
        "Notebook only presents shared post-scan results"
    )


def check_efficiency_analysis_metadata(*, verify_ignored_local: bool) -> str:
    """Validate the downstream provenance and its 11 canonical CSV records."""

    metadata_path = ROOT / "rtu_efficiency_outputs/analysis_metadata.json"
    metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
    scan_metadata = json.loads(
        (ROOT / "rtu_efficiency_outputs/scan_metadata.json").read_text(
            encoding="utf-8"
        )
    )
    expected_top_level = {
        "schema_version",
        "analysis_code_version",
        "generated_at_utc",
        "git",
        "runtime",
        "source",
        "scan_provenance",
        "scan_cache_fingerprint",
        "scan_cache_artifacts",
        "generator",
        "analysis_config",
        "unit_config",
        "artifacts",
    }
    if not isinstance(metadata, dict) or set(metadata) != expected_top_level:
        raise AssertionError("downstream analysis metadata fields differ")
    if metadata.get("schema_version") != 1:
        raise AssertionError("downstream analysis metadata must use schema v1")
    if metadata.get("analysis_code_version") != "rtu-efficiency-post-scan-v1":
        raise AssertionError("downstream analysis code version differs")

    generated_at = metadata.get("generated_at_utc")
    if not isinstance(generated_at, str) or not generated_at.endswith("Z"):
        raise AssertionError("downstream generated_at_utc is not UTC")
    try:
        parsed_generated_at = datetime.fromisoformat(
            generated_at.replace("Z", "+00:00")
        )
    except ValueError as exc:
        raise AssertionError("downstream generated_at_utc is invalid") from exc
    if parsed_generated_at.utcoffset() is None:
        raise AssertionError("downstream generated_at_utc lacks an offset")

    git_state = metadata.get("git")
    if not isinstance(git_state, dict) or set(git_state) != {
        "available",
        "commit_sha",
        "dirty",
    }:
        raise AssertionError("downstream Git state shape differs")
    if git_state.get("available") is not True:
        raise AssertionError("downstream metadata must record an available Git checkout")
    recorded_commit = git_state.get("commit_sha")
    if not isinstance(recorded_commit, str) or not re.fullmatch(
        r"[0-9a-f]{40,64}", recorded_commit
    ):
        raise AssertionError("downstream Git commit is invalid")
    if not isinstance(git_state.get("dirty"), bool):
        raise AssertionError("downstream Git dirty state must be boolean")
    current_commit = run("git", "rev-parse", "HEAD")
    if git_state["dirty"]:
        ancestry = subprocess.run(
            ["git", "merge-base", "--is-ancestor", recorded_commit, current_commit],
            cwd=ROOT,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        if ancestry.returncode != 0:
            raise AssertionError(
                "downstream metadata base commit is not an ancestor of HEAD"
            )
    elif recorded_commit != current_commit:
        raise AssertionError("downstream clean Git commit differs from HEAD")

    scan_provenance = scan_metadata.get("provenance")
    if metadata.get("scan_provenance") != scan_provenance:
        raise AssertionError("downstream scan_provenance differs from scan metadata")
    if not isinstance(scan_provenance, dict):
        raise AssertionError("scan provenance is missing")
    if metadata.get("source") != scan_provenance.get("source"):
        raise AssertionError("downstream source differs from scan provenance")
    runtime = metadata.get("runtime")
    if runtime != scan_provenance.get("runtime"):
        raise AssertionError("downstream runtime differs from scan provenance")
    if not isinstance(runtime, dict) or set(runtime) != {"python", "packages"}:
        raise AssertionError("downstream runtime shape differs")
    if not re.fullmatch(r"\d+\.\d+\.\d+", str(runtime.get("python", ""))):
        raise AssertionError("downstream Python version is invalid")
    packages = runtime.get("packages")
    if not isinstance(packages, dict) or set(packages) != {"numpy", "pandas"}:
        raise AssertionError("downstream runtime must bind numpy and pandas")
    if any(not isinstance(value, str) or not value for value in packages.values()):
        raise AssertionError("downstream package version is invalid")

    if metadata.get("scan_cache_fingerprint") != scan_metadata.get(
        "cache_fingerprint"
    ):
        raise AssertionError("downstream scan fingerprint differs")
    scan_artifacts = scan_metadata.get("cache_artifacts")
    if metadata.get("scan_cache_artifacts") != scan_artifacts:
        raise AssertionError("downstream scan artifact records differ")
    if not isinstance(scan_artifacts, dict) or set(scan_artifacts) != {
        "window",
        "sample",
        "anomaly",
        "timestamp",
    }:
        raise AssertionError("downstream metadata must bind four scan artifacts")

    generator = metadata.get("generator")
    if not isinstance(generator, dict) or set(generator) != {"path", "sha256"}:
        raise AssertionError("downstream generator record shape differs")
    if generator.get("path") != "rtu_efficiency_analysis.py":
        raise AssertionError("downstream generator must be a repository basename")
    module_path = ROOT / "rtu_efficiency_analysis.py"
    if generator.get("sha256") != sha256(module_path):
        raise AssertionError("downstream generator SHA-256 is stale")

    analysis_config = metadata.get("analysis_config")
    if not isinstance(analysis_config, dict):
        raise AssertionError("downstream analysis configuration is missing")
    scan_contract = analysis_config.get("scan_contract")
    scan_analysis_config = scan_metadata.get("cache_manifest", {}).get(
        "analysis_config", {}
    )
    expected_scan_contract = {
        "window_minutes": scan_analysis_config.get("window_minutes"),
        "expected_interval_seconds": scan_analysis_config.get(
            "expected_interval_seconds"
        ),
        "min_window_coverage": scan_analysis_config.get("min_window_coverage"),
        "thresholds": scan_analysis_config.get("thresholds"),
    }
    if scan_contract != expected_scan_contract:
        raise AssertionError("downstream scan contract differs from scan configuration")

    expected_native_units = {
        "units_confirmed": False,
        "active_power_unit": "native",
        "accumulated_energy_unit": "native",
        "active_power_to_watts": None,
        "accumulated_energy_to_wh": None,
    }
    if metadata.get("unit_config") != expected_native_units:
        raise AssertionError("canonical downstream output must use native units")

    artifacts = metadata.get("artifacts")
    if not isinstance(artifacts, dict) or tuple(artifacts) != EXPECTED_ANALYSIS_ARTIFACTS:
        raise AssertionError("downstream metadata must record exactly 11 ordered CSVs")
    tracked_names = {relative(path) for path in tracked_files()}
    verified = 0
    for name in EXPECTED_ANALYSIS_ARTIFACTS:
        record = artifacts[name]
        if not isinstance(record, dict) or set(record) != {
            "path",
            "rows",
            "bytes",
            "sha256",
        }:
            raise AssertionError(f"downstream artifact record shape differs: {name}")
        if record.get("path") != name:
            raise AssertionError(f"downstream artifact path differs: {name}")
        if (
            not isinstance(record.get("rows"), int)
            or isinstance(record.get("rows"), bool)
            or record["rows"] < 0
        ):
            raise AssertionError(f"downstream artifact row count is invalid: {name}")
        if (
            not isinstance(record.get("bytes"), int)
            or isinstance(record.get("bytes"), bool)
            or record["bytes"] <= 0
        ):
            raise AssertionError(f"downstream artifact byte size is invalid: {name}")
        if not re.fullmatch(r"[0-9a-f]{64}", str(record.get("sha256", ""))):
            raise AssertionError(f"downstream artifact SHA-256 is invalid: {name}")

        relative_name = f"rtu_efficiency_outputs/{name}"
        is_large_ignored = name in IGNORED_LARGE_ANALYSIS_ARTIFACTS
        if is_large_ignored and relative_name in tracked_names:
            raise AssertionError(f"large row-level output must remain ignored: {name}")
        if not is_large_ignored and relative_name not in tracked_names:
            raise AssertionError(f"canonical summary output must be tracked: {name}")

        artifact_path = ROOT / relative_name
        should_verify = not is_large_ignored or (
            verify_ignored_local and artifact_path.is_file()
        )
        if not should_verify:
            continue
        if not artifact_path.is_file():
            raise AssertionError(f"tracked downstream artifact is missing: {name}")
        if csv_artifact_record(artifact_path) != record:
            raise AssertionError(f"downstream artifact differs from metadata: {name}")
        verified += 1

    ignored_detail = (
        "ignored large artifacts verified when present"
        if verify_ignored_local
        else "2 ignored large artifact records retained without content reads"
    )
    return (
        "schema/code/scan provenance/native units and 11 CSV records agree; "
        f"{verified} local CSVs hashed; {ignored_detail}"
    )


def _check_change_report_static_contract() -> None:
    """Keep REPORT-001 typed, summary-only, and transaction-bound."""

    module_path = ROOT / "rtu_change_report.py"
    module_source = module_path.read_text(encoding="utf-8")
    tree = ast.parse(module_source, filename=str(module_path))
    classes = {
        node.name: node for node in tree.body if isinstance(node, ast.ClassDef)
    }
    functions = {
        node.name: node
        for node in tree.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
    }

    for class_name in (
        "ChangeReportConfig",
        "ChangeReportPaths",
        "ChangeReportInput",
        "ChangeReportResult",
    ):
        class_node = classes.get(class_name)
        if class_node is None:
            raise AssertionError(f"change-report module is missing {class_name}")
        frozen_dataclass = any(
            isinstance(decorator, ast.Call)
            and isinstance(decorator.func, ast.Name)
            and decorator.func.id == "dataclass"
            and any(
                keyword.arg == "frozen"
                and isinstance(keyword.value, ast.Constant)
                and keyword.value.value is True
                for keyword in decorator.keywords
            )
            for decorator in class_node.decorator_list
        )
        if not frozen_dataclass:
            raise AssertionError(f"{class_name} must be a frozen dataclass")
        if not any(isinstance(statement, ast.AnnAssign) for statement in class_node.body):
            raise AssertionError(f"{class_name} must expose annotated fields")

    required_functions = (
        "_load_change_report_input_unlocked",
        "load_change_report_input",
        "analyze_monthly_changes",
        "_result_integrity_context",
        "_canonical_result_integrity_sha256",
        "validate_change_report",
        "_verify_result_source_current",
        "_export_change_report_current_source",
        "export_change_report",
        "run_change_report",
        "cli",
    )
    for function_name in required_functions:
        function_node = functions.get(function_name)
        if function_node is None:
            raise AssertionError(f"change-report module is missing {function_name}")
        arguments = (
            list(function_node.args.posonlyargs)
            + list(function_node.args.args)
            + list(function_node.args.kwonlyargs)
        )
        if any(argument.annotation is None for argument in arguments):
            raise AssertionError(f"{function_name} has untyped parameters")
        if function_node.args.vararg and function_node.args.vararg.annotation is None:
            raise AssertionError(f"{function_name} has an untyped variadic parameter")
        if function_node.args.kwarg and function_node.args.kwarg.annotation is None:
            raise AssertionError(f"{function_name} has an untyped keyword parameter")
        if function_node.returns is None:
            raise AssertionError(f"{function_name} has no return annotation")

    required_symbols = (
        "CHANGE_REPORT_SCHEMA_VERSION",
        "CHANGE_REPORT_CODE_VERSION",
        "CHANGE_REPORT_METADATA_NAME",
        "CHANGE_REPORT_LOCK_NAME",
        "CHANGE_REPORT_NAME",
        "CHANGE_REPORT_CODE_PATHS",
        "DEFAULT_CHANGE_REPORT_CONFIG",
        "EXPORT_TABLES",
        "result_integrity_sha256",
    )
    missing_symbols = [
        symbol for symbol in required_symbols if symbol not in module_source
    ]
    if missing_symbols:
        raise AssertionError(
            f"change-report public contract is incomplete: {missing_symbols}"
        )
    code_path_assignments = [
        node
        for node in tree.body
        if isinstance(node, ast.Assign)
        and any(
            isinstance(target, ast.Name) and target.id == "CHANGE_REPORT_CODE_PATHS"
            for target in node.targets
        )
    ]
    expected_code_path_expressions = (
        "Path(__file__)",
        "Path(rtu_efficiency_analysis.__file__)",
        "Path(rtu_provenance.__file__)",
    )
    if len(code_path_assignments) != 1 or not isinstance(
        code_path_assignments[0].value, ast.Tuple
    ):
        raise AssertionError("change-report code provenance paths are not canonical")
    if tuple(
        ast.unparse(element) for element in code_path_assignments[0].value.elts
    ) != expected_code_path_expressions:
        raise AssertionError("change-report code provenance dependency coverage differs")

    forbidden_dependencies = (
        "import IPython",
        "from IPython",
        "import matplotlib",
        "from matplotlib",
        "import seaborn",
        "from seaborn",
        "get_ipython(",
        "exec(",
    )
    present_dependencies = [
        dependency
        for dependency in forbidden_dependencies
        if dependency in module_source
    ]
    if present_dependencies:
        raise AssertionError(
            "change-report module has Notebook/UI dependencies: "
            f"{present_dependencies}"
        )
    if 'if __name__ == "__main__":' not in module_source or (
        "raise SystemExit(cli())" not in module_source
    ):
        raise AssertionError("change-report module must expose a direct CLI entrypoint")
    if 'CHANGE_REPORT_NAME = "MONTHLY_CHANGE_REPORT.md"' not in module_source:
        raise AssertionError("change-report Markdown basename differs from REPORT-001")

    import_time_io_calls: list[str] = []
    for statement in tree.body:
        if isinstance(statement, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            continue
        if isinstance(statement, ast.If) and any(
            isinstance(child, ast.Name) and child.id == "__name__"
            for child in ast.walk(statement.test)
        ):
            continue
        for call in (child for child in ast.walk(statement) if isinstance(child, ast.Call)):
            rendered = ast.unparse(call.func)
            if rendered in {"open", "pd.read_csv", "json.load"} or rendered.endswith(
                (".read_text", ".read_bytes", ".write_text", ".write_bytes", ".mkdir")
            ):
                import_time_io_calls.append(rendered)
    if import_time_io_calls:
        raise AssertionError(
            "change-report import performs filesystem/data I/O: "
            f"{sorted(set(import_time_io_calls))}"
        )

    # REPORT-001 is deliberately downstream of two bounded, aggregate tables.
    # A filename reference to any raw, row-level, scored-window, or anomaly-run
    # input is a contract failure even if a code path is currently dormant.
    forbidden_inputs = (
        "rtu_data_full.csv",
        "rtu_data_full.csv.zip",
        "scored_15min_windows.csv",
        "window_15min.csv",
        "row_level_anomalies.csv",
        "timestamp_anomalies.csv",
        "anomaly_runs.csv",
        "top_risk_windows.csv",
        "top_relative_excess_windows.csv",
        "persistent_15min_episodes.csv",
    )
    present_inputs = [name for name in forbidden_inputs if name in module_source]
    if present_inputs:
        raise AssertionError(
            "change-report must use only daily/monthly aggregate inputs: "
            f"{present_inputs}"
        )
    for required_input in (
        "analysis_metadata.json",
        "daily_equipment_metrics.csv",
        "monthly_anomaly_exposure.csv",
    ):
        if required_input not in module_source:
            raise AssertionError(
                f"change-report aggregate input is not explicit: {required_input}"
            )

    required_lock_contracts = (
        'CHANGE_REPORT_LOCK_NAME = ".change_report.lock"',
        "def _analysis_source_lock(",
        'lock_path = paths.analysis_metadata_path.parent / ".analysis.lock"',
        "fcntl.flock(stream.fileno(), fcntl.LOCK_SH)",
        "def _verify_result_source_current(",
        "def _export_change_report_current_source(",
        "def _change_report_output_lock(",
        "fcntl.flock(stream.fileno(), fcntl.LOCK_EX)",
        "with _change_report_output_lock(paths.output_dir):",
        "paths.metadata_path.unlink(missing_ok=True)",
    )
    missing_lock_contracts = [
        fragment for fragment in required_lock_contracts if fragment not in module_source
    ]
    if missing_lock_contracts:
        raise AssertionError(
            "change-report source/output lock contract is incomplete: "
            f"{missing_lock_contracts}"
        )
    if module_source.count('".change_report.lock"') != 1:
        raise AssertionError("change-report output lock must have one canonical basename")

    public_export_source = ast.get_source_segment(
        module_source, functions["export_change_report"]
    )
    if public_export_source is None:
        raise AssertionError("change-report public export source is unavailable")
    result_validation_position = public_export_source.find(
        "validate_change_report(result)"
    )
    source_lock_position = public_export_source.find(
        "with _analysis_source_lock(paths):"
    )
    source_verify_position = public_export_source.find(
        "_verify_result_source_current(result, paths)"
    )
    locked_export_position = public_export_source.find(
        "_export_change_report_current_source(result, paths)"
    )
    if not (
        0
        <= result_validation_position
        < source_lock_position
        < source_verify_position
        < locked_export_position
    ):
        raise AssertionError(
            "change-report export must validate immutable-result integrity, then "
            "revalidate analysis sources under SH before taking the report EX lock"
        )

    run_node = functions["run_change_report"]
    run_source_locks = [
        node
        for node in run_node.body
        if isinstance(node, ast.With)
        and any(
            "_analysis_source_lock(paths)" == ast.unparse(item.context_expr)
            for item in node.items
        )
    ]
    if len(run_source_locks) != 1:
        raise AssertionError(
            "change-report run must use exactly one initial analysis shared lock"
        )
    initial_lock_calls = {
        child.func.id
        for child in ast.walk(run_source_locks[0])
        if isinstance(child, ast.Call) and isinstance(child.func, ast.Name)
    }
    if not {"_load_change_report_input_unlocked", "build_provenance"}.issubset(
        initial_lock_calls
    ):
        raise AssertionError(
            "change-report input load and provenance must share one analysis snapshot"
        )
    if "analyze_monthly_changes" in initial_lock_calls:
        raise AssertionError(
            "change-report analysis must not hold the upstream shared lock"
        )
    run_source = ast.get_source_segment(module_source, run_node)
    if run_source is None or "code_paths=CHANGE_REPORT_CODE_PATHS" not in run_source:
        raise AssertionError(
            "change-report provenance must hash the canonical dependency set"
        )

    loader_source = ast.get_source_segment(
        module_source, functions["_load_change_report_input_unlocked"]
    )
    required_loader_identity = (
        "expected_generator = {",
        '"path": Path(rtu_efficiency_analysis.__file__).name',
        '"sha256": sha256_file(rtu_efficiency_analysis.__file__)',
        "if metadata.get(\"generator\") != expected_generator:",
    )
    if loader_source is None or any(
        fragment not in loader_source for fragment in required_loader_identity
    ):
        raise AssertionError(
            "change-report loader must bind the current analysis generator identity"
        )

    validator_source = ast.get_source_segment(
        module_source, functions["validate_change_report"]
    )
    if validator_source is None or any(
        fragment not in validator_source
        for fragment in (
            "_canonical_result_integrity_sha256(",
            "result.result_integrity_sha256",
            "current != normalized_integrity",
        )
    ):
        raise AssertionError(
            "change-report validator must recalculate immutable result integrity"
        )

    export_source = ast.get_source_segment(
        module_source, functions["_export_change_report_current_source"]
    )
    if export_source is None:
        raise AssertionError("change-report locked export source is unavailable")
    unlink_position = export_source.find("paths.metadata_path.unlink(missing_ok=True)")
    csv_position = export_source.find("_atomic_write_csv(")
    report_position = export_source.find("_atomic_write_text(")
    metadata_position = export_source.find(
        "_atomic_write_json(metadata, paths.metadata_path)"
    )
    if not (
        0
        <= export_source.find("with _change_report_output_lock(paths.output_dir):")
        < unlink_position
        < csv_position
        < report_position
        < metadata_position
    ):
        raise AssertionError(
            "change-report export must remove stale metadata before artifact writes "
            "and commit metadata last"
        )
    for function_name in ("_atomic_write_csv", "_atomic_write_text", "_atomic_write_json"):
        writer = functions.get(function_name)
        writer_source = (
            ast.get_source_segment(module_source, writer) if writer is not None else None
        )
        if writer_source is None or any(
            fragment not in writer_source
            for fragment in ("NamedTemporaryFile(", "os.fsync(", "os.replace(")
        ):
            raise AssertionError(
                f"{function_name} must fsync and atomically replace a temporary file"
            )

    output_prefix = "rtu_change_report_outputs/"
    tracked_names = {relative(path) for path in tracked_files()}
    tracked_outputs = sorted(
        name for name in tracked_names if name.startswith(output_prefix)
    )
    if tracked_outputs:
        raise AssertionError(
            f"real change-report outputs must remain untracked: {tracked_outputs}"
        )
    ignore_check = subprocess.run(
        ["git", "check-ignore", "--quiet", output_prefix + "contract-probe"],
        cwd=ROOT,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    if ignore_check.returncode != 0:
        raise AssertionError("Git must ignore the entire change-report output directory")

    cli_node = functions["cli"]
    summary_nodes = []
    for node in ast.walk(cli_node):
        if not isinstance(node, ast.Assign) or not isinstance(node.value, ast.Dict):
            continue
        if any(
            isinstance(target, ast.Name) and target.id == "summary"
            for target in node.targets
        ):
            summary_nodes.append(node.value)
    if len(summary_nodes) != 1:
        raise AssertionError("change-report CLI must build exactly one JSON summary")
    summary_node = summary_nodes[0]
    if any(
        not isinstance(key, ast.Constant) or not isinstance(key.value, str)
        for key in summary_node.keys
    ):
        raise AssertionError("change-report CLI summary keys must be literal strings")
    summary_fields = tuple(key.value for key in summary_node.keys)
    expected_summary_fields = (
        "artifacts",
        "change_report_code_version",
        "change_report_schema_version",
        "equipment_aliases",
        "input_daily_rows",
        "input_monthly_rows",
        "latest_review_rows",
        "monthly_rows",
        "relative_change_rows",
    )
    if summary_fields != expected_summary_fields:
        raise AssertionError(f"change-report CLI JSON fields differ: {summary_fields}")
    rendered_values = [ast.unparse(value) for value in summary_node.values]
    forbidden_summary_values = (
        "args.analysis_metadata_path",
        "args.daily_metrics_path",
        "args.monthly_exposure_path",
        "args.output_dir",
        "paths.analysis_metadata_path",
        "paths.daily_metrics_path",
        "paths.monthly_exposure_path",
        "paths.output_dir",
        "equipment_names",
        "module_counts",
    )
    leaked_values = [
        token
        for token in forbidden_summary_values
        if any(token in value for value in rendered_values)
    ]
    if leaked_values:
        raise AssertionError(
            f"change-report CLI JSON can expose paths or identifiers: {leaked_values}"
        )


def _read_change_report_csv(
    path: Path,
    *,
    columns: tuple[str, ...],
    allow_empty: bool = False,
) -> list[dict[str, str]]:
    with path.open(encoding="utf-8", newline="") as stream:
        reader = csv.reader(stream)
        header = next(reader, [])
        if tuple(header) != columns:
            raise AssertionError(
                f"change-report CSV schema differs: {relative(path)}; got {header}"
            )
        rows: list[dict[str, str]] = []
        for line_number, values in enumerate(reader, start=2):
            if len(values) != len(columns):
                raise AssertionError(
                    f"change-report CSV row width differs: "
                    f"{relative(path)}:{line_number}"
                )
            rows.append(dict(zip(columns, values, strict=True)))
    if not rows and not allow_empty:
        raise AssertionError(f"change-report CSV has no data rows: {relative(path)}")
    return rows


def _change_report_float(
    row: dict[str, str], column: str, *, label: str
) -> float:
    try:
        value = float(row[column])
    except (KeyError, TypeError, ValueError) as exc:
        raise AssertionError(f"{label} {column} is not numeric") from exc
    if not math.isfinite(value):
        raise AssertionError(f"{label} {column} is non-finite")
    return value


def _change_report_int(row: dict[str, str], column: str, *, label: str) -> int:
    raw = row.get(column)
    if not isinstance(raw, str) or not re.fullmatch(r"-?\d+", raw):
        raise AssertionError(f"{label} {column} is not an integer")
    return int(raw)


def _change_report_bool(row: dict[str, str], column: str, *, label: str) -> bool:
    raw = row.get(column)
    if raw not in {"True", "False"}:
        raise AssertionError(f"{label} {column} is not a canonical boolean")
    return raw == "True"


def _change_report_close(left: object, right: object, *, label: str) -> None:
    if not isinstance(left, (int, float)) or isinstance(left, bool):
        raise AssertionError(f"{label} is not numeric")
    if not isinstance(right, (int, float)) or isinstance(right, bool):
        raise AssertionError(f"{label} comparison value is not numeric")
    if not math.isfinite(float(left)) or not math.isfinite(float(right)):
        raise AssertionError(f"{label} is non-finite")
    if not math.isclose(float(left), float(right), rel_tol=1e-10, abs_tol=1e-10):
        raise AssertionError(f"{label} differs: {left} != {right}")


def _change_report_source_contract() -> tuple[
    dict[str, object],
    list[dict[str, str]],
    list[dict[str, str]],
]:
    """Bind REPORT-001 to the two current canonical aggregate summaries."""

    analysis_metadata_path = ROOT / "rtu_efficiency_outputs/analysis_metadata.json"
    analysis_metadata = json.loads(analysis_metadata_path.read_text(encoding="utf-8"))
    if analysis_metadata.get("analysis_code_version") != "rtu-efficiency-post-scan-v1":
        raise AssertionError("change-report requires the canonical post-scan analysis")
    expected_generator = {
        "path": "rtu_efficiency_analysis.py",
        "sha256": sha256(ROOT / "rtu_efficiency_analysis.py"),
    }
    if analysis_metadata.get("generator") != expected_generator:
        raise AssertionError(
            "change-report upstream analysis generator differs from current code"
        )
    artifacts = analysis_metadata.get("artifacts")
    if not isinstance(artifacts, dict):
        raise AssertionError("change-report upstream artifact records are missing")

    paths_and_columns = (
        (
            "daily_equipment_metrics.csv",
            CHANGE_REPORT_DAILY_INPUT_COLUMNS,
        ),
        (
            "monthly_anomaly_exposure.csv",
            CHANGE_REPORT_MONTHLY_INPUT_COLUMNS,
        ),
    )
    parsed: list[list[dict[str, str]]] = []
    tracked_names = {relative(path) for path in tracked_files()}
    for name, columns in paths_and_columns:
        relative_name = f"rtu_efficiency_outputs/{name}"
        if relative_name not in tracked_names:
            raise AssertionError(f"change-report aggregate input must be tracked: {name}")
        path = ROOT / relative_name
        record = artifacts.get(name)
        if not isinstance(record, dict) or set(record) != {
            "path",
            "rows",
            "bytes",
            "sha256",
        }:
            raise AssertionError(f"change-report source record shape differs: {name}")
        if csv_artifact_record(path) != record:
            raise AssertionError(f"change-report source differs from metadata: {name}")
        parsed.append(_read_change_report_csv(path, columns=columns))

    daily_rows, monthly_rows = parsed
    for row in daily_rows:
        label = f"daily source {row['module(equipment)']} {row['date']}"
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", row["date"]):
            raise AssertionError(f"{label} date is not canonical")
        total = _change_report_int(row, "rows", label=label)
        low_pf = _change_report_int(row, "low_pf_rows", label=label)
        low_voltage = _change_report_int(row, "low_voltage_rows", label=label)
        if not 0 <= low_pf <= total or not 0 <= low_voltage <= total:
            raise AssertionError(f"{label} exposure counts are outside bounds")
        _change_report_close(
            _change_report_float(row, "active_power_mean", label=label),
            _change_report_float(row, "active_power_sum", label=label) / total,
            label=f"{label} active-power mean",
        )
        _change_report_close(
            _change_report_float(row, "pf_vi_weighted_pct", label=label),
            _change_report_float(row, "pf_sum", label=label) / total,
            label=f"{label} PF mean",
        )
        for column, count in (
            ("low_pf_exposure_pct", low_pf),
            ("low_voltage_exposure_pct", low_voltage),
        ):
            _change_report_close(
                _change_report_float(row, column, label=label),
                100.0 * count / total,
                label=f"{label} {column}",
            )
        for column in (
            "risk_mean",
            "relative_excess_active_power_time_native_hours",
        ):
            _change_report_float(row, column, label=label)

    for row in monthly_rows:
        label = f"monthly source {row['module(equipment)']} {row['month']}"
        if not re.fullmatch(r"\d{4}-\d{2}", row["month"]):
            raise AssertionError(f"{label} month is not canonical")
        total = _change_report_int(row, "total_rows", label=label)
        low_pf = _change_report_int(row, "low_pf_rows", label=label)
        low_voltage = _change_report_int(row, "low_voltage_rows", label=label)
        if not 0 <= low_pf <= total or not 0 <= low_voltage <= total:
            raise AssertionError(f"{label} exposure counts are outside bounds")
        for column, count in (
            ("low_pf_exposure_pct", low_pf),
            ("low_voltage_exposure_pct", low_voltage),
        ):
            _change_report_close(
                _change_report_float(row, column, label=label),
                100.0 * count / total,
                label=f"{label} {column}",
            )

    return analysis_metadata, daily_rows, monthly_rows


def _change_report_median(values: list[float]) -> float:
    if not values:
        raise AssertionError("change-report median input cannot be empty")
    ordered = sorted(values)
    middle = len(ordered) // 2
    if len(ordered) % 2:
        return ordered[middle]
    return (ordered[middle - 1] + ordered[middle]) / 2.0


def _validate_change_report_tables(
    monthly_rows: list[dict[str, str]],
    change_rows: list[dict[str, str]],
    review_rows: list[dict[str, str]],
    source_daily: list[dict[str, str]],
    source_monthly: list[dict[str, str]],
    config: dict[str, object],
    analysis_config: dict[str, object],
) -> None:
    metric_order = (
        "active_power_mean_native",
        "pf_vi_weighted_pct",
        "risk_mean",
        "low_pf_exposure_pct",
        "low_voltage_exposure_pct",
    )
    thresholds = config["practical_thresholds"]
    floors = config["robust_scale_floors"]
    if not isinstance(thresholds, dict) or not isinstance(floors, dict):
        raise AssertionError("change-report metric threshold maps are invalid")
    scan_contract = analysis_config.get("scan_contract")
    if not isinstance(scan_contract, dict):
        raise AssertionError("change-report upstream scan contract is missing")
    interval_seconds = scan_contract.get("expected_interval_seconds")
    if (
        not isinstance(interval_seconds, (int, float))
        or isinstance(interval_seconds, bool)
        or not math.isfinite(float(interval_seconds))
        or float(interval_seconds) <= 0
    ):
        raise AssertionError("change-report expected interval is invalid")
    rows_per_day_float = 86400.0 / float(interval_seconds)
    if not math.isclose(rows_per_day_float, round(rows_per_day_float)):
        raise AssertionError("change-report expected interval must divide one day")
    expected_rows_per_day = int(round(rows_per_day_float))

    modules = sorted({row["module(equipment)"] for row in source_daily})
    aliases = {module: f"EQ-{index:02d}" for index, module in enumerate(modules, 1)}
    expected_aliases = list(aliases.values())
    if set(row["module(equipment)"] for row in source_monthly) != set(modules):
        raise AssertionError("change-report daily/monthly source equipment sets differ")

    daily_groups: dict[tuple[str, str], list[dict[str, str]]] = {}
    for row in source_daily:
        daily_groups.setdefault(
            (row["module(equipment)"], row["date"][:7]), []
        ).append(row)
    monthly_source = {
        (row["module(equipment)"], row["month"]): row for row in source_monthly
    }
    if set(daily_groups) != set(monthly_source):
        raise AssertionError("change-report aggregate input month coverage differs")

    expected_monthly: list[dict[str, object]] = []
    median_specs = (
        ("active_power_mean", "active_power_daily_median", "active_power_daily_mad"),
        ("pf_vi_weighted_pct", "pf_daily_median", "pf_daily_mad"),
        ("risk_mean", "risk_daily_median", "risk_daily_mad"),
        ("low_pf_exposure_pct", "low_pf_daily_median", "low_pf_daily_mad"),
        (
            "low_voltage_exposure_pct",
            "low_voltage_daily_median",
            "low_voltage_daily_mad",
        ),
    )
    for (module, month), group in sorted(
        daily_groups.items(), key=lambda item: (aliases[item[0][0]], item[0][1])
    ):
        monthly = monthly_source[(module, month)]
        dates = {row["date"] for row in group}
        year, month_number = (int(value) for value in month.split("-"))
        calendar_days = calendar.monthrange(year, month_number)[1]
        observed_days = len(dates)
        daily_valid_rows = sum(int(row["rows"]) for row in group)
        monthly_all_rows = int(monthly["total_rows"])
        expected_month_rows = calendar_days * expected_rows_per_day
        date_coverage = min(observed_days / calendar_days, 1.0)
        daily_coverage = min(daily_valid_rows / expected_month_rows, 1.0)
        monthly_coverage = min(monthly_all_rows / expected_month_rows, 1.0)
        coverage = min(date_coverage, daily_coverage, monthly_coverage)
        if monthly_all_rows < daily_valid_rows:
            raise AssertionError("monthly all-window rows are below daily valid rows")
        expected: dict[str, object] = {
            "equipment_alias": aliases[module],
            "month": month,
            "observed_days": observed_days,
            "calendar_days": calendar_days,
            "date_coverage_ratio": date_coverage,
            "daily_valid_coverage_ratio": daily_coverage,
            "monthly_all_coverage_ratio": monthly_coverage,
            "coverage_ratio": coverage,
            "month_complete": (
                observed_days == calendar_days
                and daily_valid_rows >= expected_month_rows
                and monthly_all_rows >= expected_month_rows
            ),
            "eligible": (
                observed_days >= int(config["min_observed_days"])
                and coverage >= float(config["min_coverage_ratio"])
            ),
            "daily_valid_rows": daily_valid_rows,
            "monthly_all_rows": monthly_all_rows,
            "trailing_scope_rows": monthly_all_rows - daily_valid_rows,
            "active_power_mean_native": sum(
                float(row["active_power_sum"]) for row in group
            )
            / daily_valid_rows,
            "pf_vi_weighted_pct": sum(float(row["pf_sum"]) for row in group)
            / daily_valid_rows,
            "risk_mean": sum(
                float(row["risk_mean"]) * int(row["rows"]) for row in group
            )
            / daily_valid_rows,
            "low_pf_exposure_pct": float(monthly["low_pf_exposure_pct"]),
            "low_voltage_exposure_pct": float(
                monthly["low_voltage_exposure_pct"]
            ),
            "low_pf_rows": int(monthly["low_pf_rows"]),
            "low_voltage_rows": int(monthly["low_voltage_rows"]),
        }
        for source_column, median_column, mad_column in median_specs:
            values = [float(row[source_column]) for row in group]
            median = _change_report_median(values)
            expected[median_column] = median
            expected[mad_column] = _change_report_median(
                [abs(value - median) for value in values]
            )
        expected_monthly.append(expected)

    actual_monthly_keys = [
        (row["equipment_alias"], row["month"]) for row in monthly_rows
    ]
    expected_monthly_keys = [
        (str(row["equipment_alias"]), str(row["month"]))
        for row in expected_monthly
    ]
    if actual_monthly_keys != expected_monthly_keys:
        raise AssertionError("change-report monthly diagnostics are missing or unsorted")
    int_fields = {
        "observed_days",
        "calendar_days",
        "daily_valid_rows",
        "monthly_all_rows",
        "trailing_scope_rows",
        "low_pf_rows",
        "low_voltage_rows",
    }
    bool_fields = {"month_complete", "eligible"}
    for actual, expected in zip(monthly_rows, expected_monthly, strict=True):
        label = f"monthly diagnostics {actual['equipment_alias']} {actual['month']}"
        for field, expected_value in expected.items():
            if field in {"equipment_alias", "month"}:
                if actual[field] != expected_value:
                    raise AssertionError(f"{label} {field} differs")
            elif field in int_fields:
                if _change_report_int(actual, field, label=label) != expected_value:
                    raise AssertionError(f"{label} {field} differs")
            elif field in bool_fields:
                if _change_report_bool(actual, field, label=label) != expected_value:
                    raise AssertionError(f"{label} {field} differs")
            else:
                _change_report_close(
                    _change_report_float(actual, field, label=label),
                    expected_value,
                    label=f"{label} {field}",
                )
    if not any(int(row["trailing_scope_rows"]) > 0 for row in monthly_rows):
        raise AssertionError(
            "change-report lost the distinct all-window versus valid-window scope"
        )

    monthly_by_alias: dict[str, list[dict[str, object]]] = {}
    for row in expected_monthly:
        monthly_by_alias.setdefault(str(row["equipment_alias"]), []).append(row)
    latest_month = max(str(row["month"]) for row in expected_monthly)
    metric_specs = {
        "active_power_mean_native": (
            "percent",
            "context_only",
            "daily_valid_distribution",
            "active_power_daily_median",
            "active_power_daily_mad",
        ),
        "pf_vi_weighted_pct": (
            "percentage_point",
            "lower_is_review_direction",
            "daily_valid_distribution",
            "pf_daily_median",
            "pf_daily_mad",
        ),
        "risk_mean": (
            "percent",
            "higher_is_review_direction",
            "daily_valid_distribution",
            "risk_daily_median",
            "risk_daily_mad",
        ),
        "low_pf_exposure_pct": (
            "percentage_point",
            "higher_is_review_direction",
            "daily_valid_exposure_corroboration",
            "low_pf_daily_median",
            "low_pf_daily_mad",
        ),
        "low_voltage_exposure_pct": (
            "percentage_point",
            "higher_is_review_direction",
            "daily_valid_exposure_corroboration",
            "low_voltage_daily_median",
            "low_voltage_daily_mad",
        ),
    }

    expected_changes: list[dict[str, object]] = []
    epsilon = float(config["reference_zero_epsilon"])
    for alias in expected_aliases:
        ordered = sorted(monthly_by_alias[alias], key=lambda row: str(row["month"]))
        for reference, target in zip(ordered, ordered[1:]):
            reference_month = str(reference["month"])
            target_month = str(target["month"])
            left_year, left_month = map(int, reference_month.split("-"))
            right_year, right_month = map(int, target_month.split("-"))
            consecutive = right_year * 12 + right_month == left_year * 12 + left_month + 1
            if not consecutive:
                raise AssertionError("change-report month pairs are not consecutive")
            comparison_eligible = bool(reference["eligible"] and target["eligible"])
            provisional = target_month == latest_month and not bool(
                target["month_complete"]
            )
            for metric in metric_order:
                kind, role, robust_basis, median_column, mad_column = metric_specs[metric]
                reference_value = float(reference[metric])
                target_value = float(target[metric])
                if kind == "percent":
                    defined = abs(reference_value) > epsilon
                    change = (
                        100.0 * (target_value - reference_value) / abs(reference_value)
                        if defined
                        else 0.0
                    )
                else:
                    defined = True
                    change = target_value - reference_value
                scale = max(
                    1.4826 * float(reference[mad_column]),
                    float(floors[metric]),
                )
                robust_shift = abs(
                    float(target[median_column]) - float(reference[median_column])
                ) / scale
                threshold = float(thresholds[metric])

                def exceeded(factor: float) -> bool:
                    bound = threshold * factor
                    if role == "context_only":
                        return abs(change) >= bound
                    if role == "lower_is_review_direction":
                        return change <= -bound
                    return change >= bound

                magnitude = defined and exceeded(1.0)
                priority_magnitude = defined and exceeded(
                    float(config["priority_magnitude_factor"])
                )
                if not comparison_eligible:
                    level = "ineligible"
                elif priority_magnitude and robust_shift >= float(
                    config["priority_robust_shift"]
                ):
                    level = "priority"
                elif magnitude and robust_shift >= float(config["review_robust_shift"]):
                    level = "review"
                else:
                    level = "none"
                if not defined:
                    direction = "undefined"
                elif change > epsilon:
                    direction = "increase"
                elif change < -epsilon:
                    direction = "decrease"
                else:
                    direction = "unchanged"
                expected_changes.append(
                    {
                        "equipment_alias": alias,
                        "reference_month": reference_month,
                        "target_month": target_month,
                        "metric": metric,
                        "change_kind": kind,
                        "metric_role": role,
                        "robust_shift_basis": robust_basis,
                        "reference_value": reference_value,
                        "target_value": target_value,
                        "change_defined": defined,
                        "change_value": change,
                        "direction": direction,
                        "robust_shift": robust_shift,
                        "practical_threshold": threshold,
                        "magnitude_exceeded": magnitude,
                        "comparison_eligible": comparison_eligible,
                        "provisional": provisional,
                        "screen_level": level,
                    }
                )

    fleet_groups: dict[tuple[str, str, str], list[dict[str, object]]] = {}
    for row in expected_changes:
        fleet_groups.setdefault(
            (
                str(row["reference_month"]),
                str(row["target_month"]),
                str(row["metric"]),
            ),
            [],
        ).append(row)
    for rows in fleet_groups.values():
        valid_values = [
            float(row["change_value"])
            for row in rows
            if bool(row["comparison_eligible"] and row["change_defined"])
        ]
        median = _change_report_median(valid_values) if valid_values else 0.0
        signs = [(value > 0) - (value < 0) for value in valid_values]
        for row in rows:
            row["fleet_median_change"] = median
            if not bool(row["comparison_eligible"] and row["change_defined"]):
                fraction = 0.0
            else:
                value = float(row["change_value"])
                sign = (value > 0) - (value < 0)
                fraction = signs.count(sign) / len(signs) if signs else 0.0
            row["fleet_same_direction_fraction"] = fraction

    expected_change_keys = [
        (
            str(row["equipment_alias"]),
            str(row["reference_month"]),
            str(row["target_month"]),
            str(row["metric"]),
        )
        for row in expected_changes
    ]
    actual_change_keys = [
        (
            row["equipment_alias"],
            row["reference_month"],
            row["target_month"],
            row["metric"],
        )
        for row in change_rows
    ]
    if actual_change_keys != expected_change_keys:
        raise AssertionError("change-report relative changes are missing or unsorted")
    string_fields = {
        "equipment_alias",
        "reference_month",
        "target_month",
        "metric",
        "change_kind",
        "metric_role",
        "robust_shift_basis",
        "direction",
        "screen_level",
    }
    bool_change_fields = {
        "change_defined",
        "magnitude_exceeded",
        "comparison_eligible",
        "provisional",
    }
    for actual, expected in zip(change_rows, expected_changes, strict=True):
        label = (
            f"relative change {actual['equipment_alias']} "
            f"{actual['reference_month']}->{actual['target_month']} {actual['metric']}"
        )
        for field, expected_value in expected.items():
            if field in string_fields:
                if actual[field] != expected_value:
                    raise AssertionError(f"{label} {field} differs")
            elif field in bool_change_fields:
                if _change_report_bool(actual, field, label=label) != expected_value:
                    raise AssertionError(f"{label} {field} differs")
            else:
                _change_report_close(
                    _change_report_float(actual, field, label=label),
                    expected_value,
                    label=f"{label} {field}",
                )
        fraction = _change_report_float(
            actual, "fleet_same_direction_fraction", label=label
        )
        if not 0.0 <= fraction <= 1.0:
            raise AssertionError(f"{label} fleet fraction is outside bounds")

    expected_review: list[dict[str, object]] = []
    latest_target = max(str(row["target_month"]) for row in expected_changes)
    monthly_lookup = {
        (str(row["equipment_alias"]), str(row["month"])): row
        for row in expected_monthly
    }
    level_rank = {"ineligible": -1, "none": 0, "review": 1, "priority": 2}
    for alias in expected_aliases:
        group = [
            row
            for row in expected_changes
            if row["equipment_alias"] == alias and row["target_month"] == latest_target
        ]
        levels = [str(row["screen_level"]) for row in group]
        overall = (
            "ineligible"
            if all(level == "ineligible" for level in levels)
            else max(levels, key=lambda level: level_rank[level])
        )
        flagged = [
            str(row["metric"])
            for row in group
            if row["screen_level"] in {"review", "priority"}
        ]
        target = monthly_lookup[(alias, latest_target)]
        expected_review.append(
            {
                "equipment_alias": alias,
                "reference_month": str(group[0]["reference_month"]),
                "target_month": latest_target,
                "provisional": bool(group[0]["provisional"]),
                "target_coverage_ratio": float(target["coverage_ratio"]),
                "screen_level": overall,
                "priority_metric_count": levels.count("priority"),
                "review_metric_count": levels.count("review"),
                "flagged_metrics": ";".join(flagged),
            }
        )
    if [row["equipment_alias"] for row in review_rows] != expected_aliases:
        raise AssertionError("change-report latest review is missing or unsorted")
    for actual, expected in zip(review_rows, expected_review, strict=True):
        label = f"latest review {actual['equipment_alias']}"
        for field, expected_value in expected.items():
            if field == "provisional":
                if _change_report_bool(actual, field, label=label) != expected_value:
                    raise AssertionError(f"{label} {field} differs")
            elif field in {"priority_metric_count", "review_metric_count"}:
                if _change_report_int(actual, field, label=label) != expected_value:
                    raise AssertionError(f"{label} {field} differs")
            elif field == "target_coverage_ratio":
                _change_report_close(
                    _change_report_float(actual, field, label=label),
                    expected_value,
                    label=f"{label} {field}",
                )
            elif actual[field] != expected_value:
                raise AssertionError(f"{label} {field} differs")

    raw_names = set(modules)
    for row in (*monthly_rows, *change_rows, *review_rows):
        if any(value in raw_names for value in row.values()):
            raise AssertionError("change-report output contains a raw equipment name")


def check_change_report_integrity(*, require_local_outputs: bool) -> str:
    """Validate REPORT-001 static safety, current sources, and local artifacts."""

    _check_change_report_static_contract()
    analysis_metadata, source_daily, source_monthly = _change_report_source_contract()
    output_dir = ROOT / "rtu_change_report_outputs"
    metadata_path = output_dir / "change_report_metadata.json"
    if not output_dir.exists():
        if require_local_outputs:
            raise AssertionError(
                "full REPORT-001 check requires local change-report artifacts"
            )
        return (
            "REPORT-001 typed aggregate-only API, source hashes/formulas, "
            "analysis-SH to report-EX lock order, result-integrity validation, "
            "metadata-last commit, and ignored output contract pass; "
            "local output directory absent (CI-safe content check skipped)"
        )
    if not metadata_path.is_file():
        raise AssertionError(
            "change-report output directory exists without the metadata commit marker"
        )

    allowed_names = {
        *EXPECTED_CHANGE_REPORT_ARTIFACTS,
        "change_report_metadata.json",
        ".change_report.lock",
    }
    actual_names = {path.name for path in output_dir.iterdir()}
    if actual_names != allowed_names:
        raise AssertionError(
            "change-report output file set differs: "
            f"missing={sorted(allowed_names - actual_names)}, "
            f"extra={sorted(actual_names - allowed_names)}"
        )

    metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
    expected_top_level = {
        "schema_version",
        "change_report_code_version",
        "generated_at_utc",
        "provenance",
        "upstream",
        "config",
        "methods",
        "privacy",
        "change_report_fingerprint",
        "result_integrity_sha256",
        "interpretation",
        "results",
        "artifacts",
    }
    if not isinstance(metadata, dict) or set(metadata) != expected_top_level:
        raise AssertionError("change-report metadata fields differ")
    _assert_finite_json(metadata, label="change-report metadata")
    if metadata.get("schema_version") != 1:
        raise AssertionError("change-report metadata must use schema v1")
    if metadata.get("change_report_code_version") != "rtu-change-report-v1":
        raise AssertionError("change-report code version differs")
    generated_at = metadata.get("generated_at_utc")
    if not isinstance(generated_at, str) or not generated_at.endswith("Z"):
        raise AssertionError("change-report generated_at_utc is not UTC")
    try:
        parsed_generated_at = datetime.fromisoformat(
            generated_at.replace("Z", "+00:00")
        )
    except ValueError as exc:
        raise AssertionError("change-report generated_at_utc is invalid") from exc
    if parsed_generated_at.utcoffset() is None:
        raise AssertionError("change-report generated_at_utc lacks an offset")

    expected_config = {
        "min_observed_days": 14,
        "min_coverage_ratio": 0.8,
        "reference_zero_epsilon": 1e-12,
        "review_robust_shift": 2.0,
        "priority_robust_shift": 3.0,
        "priority_magnitude_factor": 2.0,
        "practical_thresholds": {
            "active_power_mean_native": 10.0,
            "pf_vi_weighted_pct": 1.0,
            "risk_mean": 10.0,
            "low_pf_exposure_pct": 2.0,
            "low_voltage_exposure_pct": 2.0,
        },
        "robust_scale_floors": {
            "active_power_mean_native": 1e-6,
            "pf_vi_weighted_pct": 0.1,
            "risk_mean": 1e-6,
            "low_pf_exposure_pct": 0.1,
            "low_voltage_exposure_pct": 0.1,
        },
    }
    config = metadata.get("config")
    if config != expected_config:
        raise AssertionError("change-report configuration differs from REPORT-001")

    provenance = metadata.get("provenance")
    expected_provenance_fields = {
        "schema_version",
        "generated_at_utc",
        "git",
        "source",
        "generator",
        "analysis_parameters",
        "runtime",
    }
    if not isinstance(provenance, dict) or set(provenance) != expected_provenance_fields:
        raise AssertionError("change-report provenance fields differ")
    if provenance.get("schema_version") != 1:
        raise AssertionError("change-report provenance must use schema v1")
    if provenance.get("generated_at_utc") != generated_at:
        raise AssertionError("change-report metadata and provenance times differ")
    if provenance.get("analysis_parameters") != config:
        raise AssertionError("change-report provenance configuration differs")

    git_state = provenance.get("git")
    if not isinstance(git_state, dict) or set(git_state) != {
        "available",
        "commit_sha",
        "dirty",
    }:
        raise AssertionError("change-report Git state shape differs")
    if git_state.get("available") is not True:
        raise AssertionError("change-report provenance must record a Git checkout")
    recorded_commit = git_state.get("commit_sha")
    if not isinstance(recorded_commit, str) or not re.fullmatch(
        r"[0-9a-f]{40,64}", recorded_commit
    ):
        raise AssertionError("change-report provenance Git commit is invalid")
    if not isinstance(git_state.get("dirty"), bool):
        raise AssertionError("change-report Git dirty state must be boolean")
    current_commit = run("git", "rev-parse", "HEAD")
    if git_state["dirty"]:
        ancestry = subprocess.run(
            ["git", "merge-base", "--is-ancestor", recorded_commit, current_commit],
            cwd=ROOT,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        if ancestry.returncode != 0:
            raise AssertionError(
                "change-report provenance base commit is not an ancestor of HEAD"
            )
    elif recorded_commit != current_commit:
        raise AssertionError("change-report clean Git commit differs from HEAD")

    generator = provenance.get("generator")
    if not isinstance(generator, dict) or set(generator) != {
        "version",
        "code_sha256",
        "files",
    }:
        raise AssertionError("change-report generator record shape differs")
    if generator.get("version") != "rtu-change-report-v1":
        raise AssertionError("change-report generator version differs")
    code_files = generator.get("files")
    expected_code_paths = (
        "rtu_change_report.py",
        "rtu_efficiency_analysis.py",
        "rtu_provenance.py",
    )
    if not isinstance(code_files, list) or tuple(
        record.get("path") if isinstance(record, dict) else None
        for record in code_files
    ) != expected_code_paths:
        raise AssertionError("change-report generator code paths or order differ")
    canonical_code_records: list[dict[str, str]] = []
    for record in code_files:
        if not isinstance(record, dict) or set(record) != {"path", "sha256"}:
            raise AssertionError("change-report generator contains an invalid code record")
        code_path = ROOT / record["path"]
        digest = record.get("sha256")
        if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest):
            raise AssertionError(f"change-report code hash is invalid: {record['path']}")
        if not code_path.is_file() or sha256(code_path) != digest:
            raise AssertionError(
                f"change-report generator code hash is stale: {record['path']}"
            )
        canonical_code_records.append({"path": record["path"], "sha256": digest})
    expected_code_sha = hashlib.sha256(
        json.dumps(
            canonical_code_records,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        ).encode("utf-8")
    ).hexdigest()
    if generator.get("code_sha256") != expected_code_sha:
        raise AssertionError("change-report combined generator code hash differs")

    runtime = provenance.get("runtime")
    if not isinstance(runtime, dict) or set(runtime) != {"python", "packages"}:
        raise AssertionError("change-report runtime shape differs")
    if not re.fullmatch(r"\d+\.\d+\.\d+", str(runtime.get("python", ""))):
        raise AssertionError("change-report Python version is invalid")
    packages = runtime.get("packages")
    if not isinstance(packages, dict) or set(packages) != {"numpy", "pandas"}:
        raise AssertionError("change-report runtime must bind numpy and pandas")
    if any(not isinstance(value, str) or not value for value in packages.values()):
        raise AssertionError("change-report package version is invalid")

    upstream = metadata.get("upstream")
    expected_upstream_fields = {
        "analysis_code_version",
        "analysis_config",
        "unit_config",
        "raw_source",
        "scan_cache_fingerprint",
        "analysis_metadata",
        "daily_metrics",
        "monthly_exposure",
    }
    if not isinstance(upstream, dict) or set(upstream) != expected_upstream_fields:
        raise AssertionError("change-report upstream binding fields differ")
    for field, metadata_field in (
        ("analysis_code_version", "analysis_code_version"),
        ("analysis_config", "analysis_config"),
        ("unit_config", "unit_config"),
        ("raw_source", "source"),
        ("scan_cache_fingerprint", "scan_cache_fingerprint"),
    ):
        if upstream.get(field) != analysis_metadata.get(metadata_field):
            raise AssertionError(f"change-report upstream {field} differs")
    scan_fingerprint = upstream.get("scan_cache_fingerprint")
    if not isinstance(scan_fingerprint, str) or not re.fullmatch(
        r"[0-9a-f]{64}", scan_fingerprint
    ):
        raise AssertionError("change-report scan fingerprint is invalid")
    analysis_metadata_path = ROOT / "rtu_efficiency_outputs/analysis_metadata.json"
    expected_analysis_record = {
        "path": "analysis_metadata.json",
        "bytes": analysis_metadata_path.stat().st_size,
        "sha256": sha256(analysis_metadata_path),
    }
    if upstream.get("analysis_metadata") != expected_analysis_record:
        raise AssertionError("change-report analysis metadata source record is stale")
    analysis_artifacts = analysis_metadata.get("artifacts")
    if not isinstance(analysis_artifacts, dict):
        raise AssertionError("change-report analysis artifact records are missing")
    daily_record = analysis_artifacts.get("daily_equipment_metrics.csv")
    monthly_record = analysis_artifacts.get("monthly_anomaly_exposure.csv")
    if upstream.get("daily_metrics") != daily_record:
        raise AssertionError("change-report daily source record differs")
    if upstream.get("monthly_exposure") != monthly_record:
        raise AssertionError("change-report monthly source record differs")
    expected_provenance_source = {
        "file_name": "daily_equipment_metrics.csv",
        "size_bytes": daily_record["bytes"],
        "sha256": daily_record["sha256"],
    }
    if provenance.get("source") != expected_provenance_source:
        raise AssertionError("change-report provenance source differs from daily input")

    expected_methods = {
        "input_scope": {
            "daily": "valid-window daily aggregate",
            "monthly_exposure": "all-window monthly aggregate",
        },
        "active_power_monthly": "sum(active_power_sum) / sum(daily valid rows)",
        "pf_monthly": "sum(pf_sum) / sum(daily valid rows)",
        "risk_monthly": "daily risk proxy weighted by daily valid rows",
        "exposure_monthly": "canonical monthly all-window count / denominator",
        "coverage": "minimum of calendar-date, daily-valid-row, and monthly-all-row coverage",
        "change": "percent for active power/risk; percentage point for PF/exposure",
        "robust_shift": "absolute daily-valid median shift / max(1.4826 * reference MAD, metric floor)",
        "exposure_robust_basis": "daily-valid exposure corroboration, not same-scope standardization",
        "screening": "directional practical magnitude plus robust-shift threshold",
        "active_power_direction": "context-only; neither increase nor decrease implies deterioration",
    }
    methods = metadata.get("methods")
    if methods != expected_methods:
        raise AssertionError("change-report method contract differs")

    expected_privacy = {
        "equipment_alias_strategy": "sorted-private-name-to-EQ-index",
        "alias_scope": "output-local pseudonymization",
        "anonymous_or_linkage_safe": False,
        "exports_raw_equipment_names": False,
        "exports_day_timestamps": False,
        "repository_context_linkability": True,
        "public_release_safe": False,
        "output_directory_git_ignored": True,
        "output_directory_outside_repository": False,
    }
    privacy = metadata.get("privacy")
    if privacy != expected_privacy:
        raise AssertionError("change-report privacy contract differs")

    interpretation = metadata.get("interpretation")
    if not isinstance(interpretation, dict) or set(interpretation) != {
        "scope",
        "caveat",
        "statistical_significance_estimated",
        "fault_or_efficiency_estimated",
    }:
        raise AssertionError("change-report interpretation fields differ")
    if interpretation.get("scope") != "label-free descriptive relative-change screening":
        raise AssertionError("change-report interpretation scope differs")
    if interpretation.get("statistical_significance_estimated") is not False or (
        interpretation.get("fault_or_efficiency_estimated") is not False
    ):
        raise AssertionError("change-report interpretation makes unsupported estimates")
    caveat = interpretation.get("caveat")
    required_caveat_fragments = (
        "false-positive rate",
        "energy efficiency",
        "statistical significance",
        "Units remain unconfirmed/native",
        "Weather, season, schedule, load, coverage, and autocorrelation",
        "not anonymous or linkage-safe",
        "not approved for public release or deployment",
    )
    if not isinstance(caveat, str) or any(
        fragment not in caveat for fragment in required_caveat_fragments
    ):
        raise AssertionError("change-report metadata omits required caveats")

    for value in _sensitivity_json_strings(metadata):
        if value.startswith(("/Users/", "/home/", "C:\\")):
            raise AssertionError("change-report metadata contains an absolute local path")

    artifacts = metadata.get("artifacts")
    if not isinstance(artifacts, dict) or set(artifacts) != set(
        EXPECTED_CHANGE_REPORT_ARTIFACTS
    ):
        raise AssertionError("change-report metadata must record exactly four artifacts")
    parsed_tables: dict[str, list[dict[str, str]]] = {}
    for name, columns in EXPECTED_CHANGE_REPORT_ARTIFACTS.items():
        path = output_dir / name
        record = artifacts.get(name)
        expected_record_fields = {"path", "bytes", "sha256"}
        if columns is not None:
            expected_record_fields.add("rows")
        if not isinstance(record, dict) or set(record) != expected_record_fields:
            raise AssertionError(f"change-report artifact record shape differs: {name}")
        if record.get("path") != name:
            raise AssertionError(f"change-report artifact path differs: {name}")
        if not isinstance(record.get("bytes"), int) or record["bytes"] <= 0:
            raise AssertionError(f"change-report artifact byte size is invalid: {name}")
        if not re.fullmatch(r"[0-9a-f]{64}", str(record.get("sha256", ""))):
            raise AssertionError(f"change-report artifact SHA-256 is invalid: {name}")
        if not path.is_file():
            raise AssertionError(f"change-report artifact is missing: {name}")
        if path.stat().st_size != record["bytes"] or sha256(path) != record["sha256"]:
            raise AssertionError(f"change-report artifact differs from metadata: {name}")
        if columns is not None:
            rows = _read_change_report_csv(path, columns=columns)
            if record.get("rows") != len(rows):
                raise AssertionError(f"change-report artifact row count differs: {name}")
            if csv_artifact_record(path) != record:
                raise AssertionError(f"change-report CSV record differs: {name}")
            parsed_tables[name] = rows

    monthly_rows = parsed_tables["monthly_equipment_diagnostics.csv"]
    change_rows = parsed_tables["monthly_relative_changes.csv"]
    review_rows = parsed_tables["latest_equipment_review.csv"]
    _validate_change_report_tables(
        monthly_rows,
        change_rows,
        review_rows,
        source_daily,
        source_monthly,
        config,
        analysis_metadata["analysis_config"],
    )

    results = metadata.get("results")
    expected_results = {
        "input_daily_rows": len(source_daily),
        "input_monthly_rows": len(source_monthly),
        "equipment_aliases": len({row["equipment_alias"] for row in monthly_rows}),
        "monthly_rows": len(monthly_rows),
        "relative_change_rows": len(change_rows),
        "latest_review_rows": len(review_rows),
        "latest_priority_equipment": sum(
            row["screen_level"] == "priority" for row in review_rows
        ),
        "latest_review_equipment": sum(
            row["screen_level"] == "review" for row in review_rows
        ),
        "latest_provisional": any(
            _change_report_bool(row, "provisional", label="latest review")
            for row in review_rows
        ),
    }
    if results != expected_results:
        raise AssertionError("change-report result summary differs from artifacts")

    report_path = output_dir / "MONTHLY_CHANGE_REPORT.md"
    report = report_path.read_text(encoding="utf-8")
    required_report_fragments = (
        "기술적 상대 변화 screening",
        "valid-window",
        "all-window",
        "false-positive rate",
        "unconfirmed/native",
        "통계적 유의성",
        "익명화가 아니라",
        "재연결 가능",
        "공개 릴리스·배포 승인을 받지 않았다",
    )
    if any(fragment not in report for fragment in required_report_fragments):
        raise AssertionError("monthly change report omits required methods or caveats")
    raw_names = {row["module(equipment)"] for row in source_daily}
    privacy_text = report + "\n" + json.dumps(metadata, ensure_ascii=False)
    privacy_text += "\n" + "\n".join(
        (output_dir / name).read_text(encoding="utf-8")
        for name in EXPECTED_CHANGE_REPORT_ARTIFACTS
        if name.endswith(".csv")
    )
    if any(name in privacy_text for name in raw_names):
        raise AssertionError("change-report artifacts contain a raw equipment name")

    fingerprint_payload = {
        "schema_version": metadata["schema_version"],
        "code_version": metadata["change_report_code_version"],
        "generator_code_sha256": generator["code_sha256"],
        "runtime": runtime,
        "source": {
            "analysis_code_version": upstream["analysis_code_version"],
            "raw_source_sha256": upstream["raw_source"]["sha256"],
            "scan_cache_fingerprint": scan_fingerprint,
            "daily_sha256": daily_record["sha256"],
            "monthly_sha256": monthly_record["sha256"],
        },
        "analysis_config": upstream["analysis_config"],
        "unit_config": upstream["unit_config"],
        "config": config,
        "methods": methods,
        "privacy": privacy,
    }
    fingerprint = metadata.get("change_report_fingerprint")
    if not isinstance(fingerprint, str) or not re.fullmatch(r"[0-9a-f]{64}", fingerprint):
        raise AssertionError("change-report fingerprint is invalid")
    if canonical_json_fingerprint(fingerprint_payload) != fingerprint:
        raise AssertionError("change-report fingerprint differs from canonical inputs")

    integrity_context = {
        "config": config,
        "input_daily_rows": results["input_daily_rows"],
        "input_monthly_rows": results["input_monthly_rows"],
        "equipment_alias_count": results["equipment_aliases"],
        "analysis_code_version": upstream["analysis_code_version"],
        "analysis_config": upstream["analysis_config"],
        "unit_config": upstream["unit_config"],
        "raw_source": upstream["raw_source"],
        "scan_cache_fingerprint": scan_fingerprint,
        "daily_artifact": daily_record,
        "monthly_artifact": monthly_record,
        "analysis_metadata_artifact": expected_analysis_record,
        "provenance": provenance,
    }
    integrity_digest = hashlib.sha256()
    integrity_digest.update(b"rtu-change-report-result-integrity-v1\0")
    integrity_digest.update(
        json.dumps(
            integrity_context,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        ).encode("utf-8")
    )
    for name in (
        "monthly_equipment_diagnostics.csv",
        "monthly_relative_changes.csv",
        "latest_equipment_review.csv",
    ):
        integrity_digest.update(name.encode("utf-8") + b"\0")
        integrity_digest.update((output_dir / name).read_bytes())
    integrity_digest.update(b"MONTHLY_CHANGE_REPORT.md\0")
    integrity_digest.update(report.encode("utf-8"))
    result_integrity = metadata.get("result_integrity_sha256")
    if not isinstance(result_integrity, str) or not re.fullmatch(
        r"[0-9a-f]{64}", result_integrity
    ):
        raise AssertionError("change-report result-integrity SHA-256 is invalid")
    if integrity_digest.hexdigest() != result_integrity:
        raise AssertionError("change-report result-integrity SHA-256 differs")

    return (
        "REPORT-001 current analysis metadata and exact daily/monthly source records agree; "
        "typed aggregate-only API, SH-to-EX stale-source revalidation, result-integrity "
        "validation, metadata-last atomic commit, ignored/untracked local outputs, exact "
        "schemas/sorts/finite values/scope-separated formulas/screening/config/privacy/"
        "caveats/fingerprint and four artifact hashes pass"
    )


def _check_sensitivity_static_contract() -> None:
    """Keep sensitivity typed, explicitly pseudonymized, and transaction-bound."""

    module_path = ROOT / "rtu_sensitivity.py"
    module_source = module_path.read_text(encoding="utf-8")
    tree = ast.parse(module_source, filename=str(module_path))
    classes = {
        node.name: node for node in tree.body if isinstance(node, ast.ClassDef)
    }
    functions = {
        node.name: node
        for node in tree.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
    }

    for class_name in (
        "SensitivityConfig",
        "SensitivityPaths",
        "SensitivityInput",
        "SensitivityResult",
    ):
        class_node = classes.get(class_name)
        if class_node is None:
            raise AssertionError(f"sensitivity module is missing {class_name}")
        frozen_dataclass = any(
            isinstance(decorator, ast.Call)
            and isinstance(decorator.func, ast.Name)
            and decorator.func.id == "dataclass"
            and any(
                keyword.arg == "frozen"
                and isinstance(keyword.value, ast.Constant)
                and keyword.value.value is True
                for keyword in decorator.keywords
            )
            for decorator in class_node.decorator_list
        )
        if not frozen_dataclass:
            raise AssertionError(f"{class_name} must be a frozen dataclass")
        if not any(isinstance(statement, ast.AnnAssign) for statement in class_node.body):
            raise AssertionError(f"{class_name} must expose annotated fields")

    required_functions = (
        "load_sensitivity_input",
        "build_weight_scenarios",
        "_canonical_result_integrity_sha256",
        "_result_integrity_context",
        "analyze_sensitivity",
        "validate_sensitivity",
        "_verify_result_source_current",
        "_export_sensitivity_current_source",
        "export_sensitivity",
        "run_sensitivity",
        "cli",
    )
    for function_name in required_functions:
        function_node = functions.get(function_name)
        if function_node is None:
            raise AssertionError(f"sensitivity module is missing {function_name}")
        arguments = (
            list(function_node.args.posonlyargs)
            + list(function_node.args.args)
            + list(function_node.args.kwonlyargs)
        )
        if any(argument.annotation is None for argument in arguments):
            raise AssertionError(f"{function_name} has untyped parameters")
        if function_node.args.vararg and function_node.args.vararg.annotation is None:
            raise AssertionError(f"{function_name} has an untyped variadic parameter")
        if function_node.args.kwarg and function_node.args.kwarg.annotation is None:
            raise AssertionError(f"{function_name} has an untyped keyword parameter")
        if function_node.returns is None:
            raise AssertionError(f"{function_name} has no return annotation")

    required_symbols = (
        "SENSITIVITY_SCHEMA_VERSION",
        "SENSITIVITY_CODE_VERSION",
        "SENSITIVITY_METADATA_NAME",
        "SENSITIVITY_LOCK_NAME",
        "SENSITIVITY_CODE_PATHS",
        "DEFAULT_SENSITIVITY_CONFIG",
        "EXPORT_TABLES",
        "result_integrity_sha256",
    )
    missing_symbols = [
        symbol for symbol in required_symbols if symbol not in module_source
    ]
    if missing_symbols:
        raise AssertionError(
            f"sensitivity module public contract is incomplete: {missing_symbols}"
        )
    code_path_assignments = [
        node
        for node in tree.body
        if isinstance(node, ast.Assign)
        and any(
            isinstance(target, ast.Name) and target.id == "SENSITIVITY_CODE_PATHS"
            for target in node.targets
        )
    ]
    expected_code_path_expressions = (
        "Path(__file__)",
        "Path(rtu_efficiency_analysis.__file__)",
        "Path(rtu_efficiency_scan.__file__)",
        "Path(rtu_provenance.__file__)",
    )
    if len(code_path_assignments) != 1 or not isinstance(
        code_path_assignments[0].value, ast.Tuple
    ):
        raise AssertionError("sensitivity code provenance paths are not canonical")
    if tuple(
        ast.unparse(element) for element in code_path_assignments[0].value.elts
    ) != expected_code_path_expressions:
        raise AssertionError("sensitivity code provenance dependency coverage differs")

    forbidden_dependencies = (
        "import IPython",
        "from IPython",
        "import matplotlib",
        "from matplotlib",
        "import seaborn",
        "from seaborn",
        "get_ipython(",
        "exec(",
    )
    present_dependencies = [
        dependency
        for dependency in forbidden_dependencies
        if dependency in module_source
    ]
    if present_dependencies:
        raise AssertionError(
            "sensitivity module has Notebook/UI dependencies: "
            f"{present_dependencies}"
        )
    if 'if __name__ == "__main__":' not in module_source or (
        "raise SystemExit(cli())" not in module_source
    ):
        raise AssertionError("sensitivity module must expose a direct CLI entrypoint")

    required_lock_contracts = (
        'SENSITIVITY_LOCK_NAME = ".sensitivity.lock"',
        "def _analysis_source_lock(",
        'lock_path = paths.analysis_metadata_path.parent / ".analysis.lock"',
        "fcntl.flock(stream.fileno(), fcntl.LOCK_SH)",
        "def _verify_result_source_current(",
        "current_metadata = _hash_artifact(",
        "current_scored = _hash_artifact(paths.scored_windows_path, include_rows=True)",
        "if current_metadata != dict(result.analysis_metadata_artifact):",
        "if current_scored != dict(result.scored_artifact):",
        "def _export_sensitivity_current_source(",
        "def _sensitivity_output_lock(",
        "lock_path = output_dir / SENSITIVITY_LOCK_NAME",
        "fcntl.flock(stream.fileno(), fcntl.LOCK_EX)",
        "with _sensitivity_output_lock(paths.output_dir):",
        "paths.metadata_path.unlink(missing_ok=True)",
    )
    missing_lock_contracts = [
        fragment
        for fragment in required_lock_contracts
        if fragment not in module_source
    ]
    if missing_lock_contracts:
        raise AssertionError(
            "sensitivity source/output lock contract is incomplete: "
            f"{missing_lock_contracts}"
        )
    if module_source.count('".sensitivity.lock"') != 1:
        raise AssertionError("sensitivity output lock must have one canonical basename")

    public_export_source = ast.get_source_segment(
        module_source, functions["export_sensitivity"]
    )
    if public_export_source is None:
        raise AssertionError("sensitivity public export source is unavailable")
    source_lock_position = public_export_source.find("with _analysis_source_lock(paths):")
    result_validation_position = public_export_source.find(
        "validate_sensitivity(result)"
    )
    source_verify_position = public_export_source.find(
        "_verify_result_source_current(result, paths)"
    )
    locked_export_position = public_export_source.find(
        "_export_sensitivity_current_source(result, paths)"
    )
    if not (
        0
        <= result_validation_position
        < source_lock_position
        < source_verify_position
        < locked_export_position
    ):
        raise AssertionError(
            "sensitivity export must validate immutable-result integrity, then "
            "revalidate the upstream generation under analysis SH before taking "
            "the sensitivity output lock"
        )

    run_node = functions["run_sensitivity"]
    run_source_locks = [
        node
        for node in run_node.body
        if isinstance(node, ast.With)
        and any(
            "_analysis_source_lock(paths)" == ast.unparse(item.context_expr)
            for item in node.items
        )
    ]
    if len(run_source_locks) != 1:
        raise AssertionError(
            "sensitivity run must use exactly one initial analysis shared lock"
        )
    initial_lock_calls = {
        child.func.id
        for child in ast.walk(run_source_locks[0])
        if isinstance(child, ast.Call) and isinstance(child.func, ast.Name)
    }
    if not {"_load_sensitivity_input_unlocked", "build_provenance"}.issubset(
        initial_lock_calls
    ):
        raise AssertionError(
            "sensitivity input load and provenance must share one analysis snapshot"
        )
    if "analyze_sensitivity" in initial_lock_calls:
        raise AssertionError(
            "sensitivity numerical analysis must not hold the upstream shared lock"
        )
    run_source = ast.get_source_segment(module_source, run_node)
    if run_source is None or "code_paths=SENSITIVITY_CODE_PATHS" not in run_source:
        raise AssertionError(
            "sensitivity provenance must hash the canonical dependency set"
        )

    loader_source = ast.get_source_segment(
        module_source, functions["_load_sensitivity_input_unlocked"]
    )
    required_loader_identity = (
        "expected_analysis_generator = {",
        '"path": Path(rtu_efficiency_analysis.__file__).name',
        '"sha256": sha256_file(rtu_efficiency_analysis.__file__)',
        "if generator != expected_analysis_generator:",
    )
    if loader_source is None or any(
        fragment not in loader_source for fragment in required_loader_identity
    ):
        raise AssertionError(
            "sensitivity loader must bind the current analysis generator identity"
        )

    export_source = ast.get_source_segment(
        module_source, functions["_export_sensitivity_current_source"]
    )
    if export_source is None:
        raise AssertionError("sensitivity export source is unavailable")
    unlink_position = export_source.find("paths.metadata_path.unlink(missing_ok=True)")
    csv_position = export_source.find("_atomic_write_csv(")
    report_position = export_source.find("_atomic_write_text(")
    metadata_position = export_source.find(
        "_atomic_write_json(metadata, paths.metadata_path)"
    )
    if not (
        0
        <= export_source.find("with _sensitivity_output_lock(paths.output_dir):")
        < unlink_position
        < csv_position
        < report_position
        < metadata_position
    ):
        raise AssertionError(
            "sensitivity export must remove stale metadata before artifact writes "
            "and commit metadata last"
        )
    for function_name in ("_atomic_write_csv", "_atomic_write_text", "_atomic_write_json"):
        writer = functions.get(function_name)
        writer_source = (
            ast.get_source_segment(module_source, writer) if writer is not None else None
        )
        if writer_source is None or any(
            fragment not in writer_source
            for fragment in ("NamedTemporaryFile(", "os.fsync(", "os.replace(")
        ):
            raise AssertionError(
                f"{function_name} must fsync and atomically replace a temporary file"
            )

    ignore_entry = "/rtu_sensitivity_outputs/.sensitivity.lock"
    ignore_lines = {
        line.strip()
        for line in (ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()
    }
    if ignore_entry not in ignore_lines:
        raise AssertionError(".sensitivity.lock must have an explicit ignore rule")
    ignore_check = subprocess.run(
        [
            "git",
            "check-ignore",
            "--quiet",
            "rtu_sensitivity_outputs/.sensitivity.lock",
        ],
        cwd=ROOT,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    if ignore_check.returncode != 0:
        raise AssertionError("Git does not ignore .sensitivity.lock")

    cli_node = functions["cli"]
    summary_nodes = []
    for node in ast.walk(cli_node):
        if not isinstance(node, ast.Assign) or not isinstance(node.value, ast.Dict):
            continue
        if any(
            isinstance(target, ast.Name) and target.id == "summary"
            for target in node.targets
        ):
            summary_nodes.append(node.value)
    if len(summary_nodes) != 1:
        raise AssertionError("sensitivity CLI must build exactly one JSON summary")
    summary_node = summary_nodes[0]
    if any(
        not isinstance(key, ast.Constant) or not isinstance(key.value, str)
        for key in summary_node.keys
    ):
        raise AssertionError("sensitivity CLI summary keys must be literal strings")
    summary_fields = tuple(key.value for key in summary_node.keys)
    expected_summary_fields = (
        "artifacts",
        "decision_scenarios",
        "equipment_aliases",
        "input_rows",
        "scan_cache_fingerprint",
        "sensitivity_code_version",
        "sensitivity_schema_version",
        "weight_scenarios",
    )
    if summary_fields != expected_summary_fields:
        raise AssertionError(
            f"sensitivity CLI JSON fields differ: {summary_fields}"
        )
    rendered_values = [ast.unparse(value) for value in summary_node.values]
    forbidden_summary_values = (
        "args.scored_windows_path",
        "args.analysis_metadata_path",
        "args.output_dir",
        "paths.scored_windows_path",
        "paths.analysis_metadata_path",
        "paths.output_dir",
        "module_counts",
        "equipment_names",
    )
    leaked_values = [
        token
        for token in forbidden_summary_values
        if any(token in value for value in rendered_values)
    ]
    if leaked_values:
        raise AssertionError(
            f"sensitivity CLI JSON can expose paths or identifiers: {leaked_values}"
        )


def _sensitivity_sha256(value: object, *, label: str) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{64}", value):
        raise AssertionError(f"{label} is not a canonical SHA-256")
    return value


def _sensitivity_artifact_record(
    record: object,
    *,
    name: str,
    include_rows: bool,
) -> dict[str, object]:
    expected_fields = {"path", "bytes", "sha256"}
    if include_rows:
        expected_fields.add("rows")
    if not isinstance(record, dict) or set(record) != expected_fields:
        raise AssertionError(f"sensitivity artifact record shape differs: {name}")
    if record.get("path") != name:
        raise AssertionError(f"sensitivity artifact path differs: {name}")
    size = record.get("bytes")
    if not isinstance(size, int) or isinstance(size, bool) or size <= 0:
        raise AssertionError(f"sensitivity artifact byte size is invalid: {name}")
    _sensitivity_sha256(record.get("sha256"), label=f"{name} artifact hash")
    if include_rows:
        rows = record.get("rows")
        if not isinstance(rows, int) or isinstance(rows, bool) or rows <= 0:
            raise AssertionError(f"sensitivity artifact row count is invalid: {name}")
    return record


def _read_sensitivity_csv(
    path: Path,
    *,
    columns: tuple[str, ...],
) -> list[dict[str, str]]:
    with path.open(encoding="utf-8", newline="") as stream:
        reader = csv.reader(stream)
        header = next(reader, [])
        if tuple(header) != columns:
            raise AssertionError(
                f"sensitivity CSV schema differs: {relative(path)}; got {header}"
            )
        rows: list[dict[str, str]] = []
        for line_number, values in enumerate(reader, start=2):
            if len(values) != len(columns):
                raise AssertionError(
                    f"sensitivity CSV row width differs: {relative(path)}:{line_number}"
                )
            rows.append(dict(zip(columns, values, strict=True)))
    if not rows:
        raise AssertionError(f"sensitivity CSV has no data rows: {relative(path)}")
    return rows


def _sensitivity_float(row: dict[str, str], column: str, *, label: str) -> float:
    try:
        value = float(row[column])
    except (KeyError, TypeError, ValueError) as exc:
        raise AssertionError(f"{label} {column} is not numeric") from exc
    if not math.isfinite(value):
        raise AssertionError(f"{label} {column} is non-finite")
    return value


def _sensitivity_int(row: dict[str, str], column: str, *, label: str) -> int:
    raw = row.get(column)
    if not isinstance(raw, str) or not re.fullmatch(r"-?\d+", raw):
        raise AssertionError(f"{label} {column} is not an integer")
    return int(raw)


def _sensitivity_close(left: object, right: object, *, label: str) -> None:
    if not isinstance(left, (int, float)) or isinstance(left, bool):
        raise AssertionError(f"{label} is not numeric")
    if not isinstance(right, (int, float)) or isinstance(right, bool):
        raise AssertionError(f"{label} comparison value is not numeric")
    if not math.isfinite(float(left)) or not math.isfinite(float(right)):
        raise AssertionError(f"{label} is non-finite")
    if not math.isclose(float(left), float(right), rel_tol=1e-10, abs_tol=1e-12):
        raise AssertionError(f"{label} differs: {left} != {right}")


def _assert_finite_json(value: object, *, label: str) -> None:
    if isinstance(value, float) and not math.isfinite(value):
        raise AssertionError(f"{label} contains a non-finite number")
    if isinstance(value, dict):
        for key, child in value.items():
            _assert_finite_json(child, label=f"{label}.{key}")
    elif isinstance(value, list):
        for index, child in enumerate(value):
            _assert_finite_json(child, label=f"{label}[{index}]")


def _sensitivity_json_strings(value: object) -> list[str]:
    strings: list[str] = []
    pending = [value]
    while pending:
        item = pending.pop()
        if isinstance(item, str):
            strings.append(item)
        elif isinstance(item, dict):
            pending.extend(item.values())
        elif isinstance(item, list):
            pending.extend(item)
    return strings


def _sensitivity_factor_token(value: float) -> str:
    return format(value, ".12g").replace("-", "m").replace(".", "p")


def check_sensitivity_integrity(*, verify_ignored_local: bool) -> str:
    """Validate SENS-001 code, provenance, bounded artifacts, and invariants."""

    _check_sensitivity_static_contract()
    output_dir = ROOT / "rtu_sensitivity_outputs"
    metadata_path = output_dir / "sensitivity_metadata.json"
    metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
    expected_top_level = {
        "schema_version",
        "sensitivity_code_version",
        "generated_at_utc",
        "provenance",
        "upstream",
        "config",
        "methods",
        "privacy",
        "sensitivity_fingerprint",
        "interpretation",
        "results",
        "artifacts",
    }
    if not isinstance(metadata, dict) or set(metadata) != expected_top_level:
        raise AssertionError("sensitivity metadata fields differ")
    _assert_finite_json(metadata, label="sensitivity metadata")
    if metadata.get("schema_version") != 1:
        raise AssertionError("sensitivity metadata must use schema v1")
    if metadata.get("sensitivity_code_version") != "rtu-sensitivity-v1":
        raise AssertionError("sensitivity code version differs")
    generated_at = metadata.get("generated_at_utc")
    if not isinstance(generated_at, str) or not generated_at.endswith("Z"):
        raise AssertionError("sensitivity generated_at_utc is not UTC")
    try:
        parsed_generated_at = datetime.fromisoformat(
            generated_at.replace("Z", "+00:00")
        )
    except ValueError as exc:
        raise AssertionError("sensitivity generated_at_utc is invalid") from exc
    if parsed_generated_at.utcoffset() is None:
        raise AssertionError("sensitivity generated_at_utc lacks an offset")

    expected_config = {
        "top_k": 50,
        "equipment_tail_quantile": 0.95,
        "decision_quantiles": [
            {"watch": 0.9, "high": 0.95},
            {"watch": 0.95, "high": 0.99},
            {"watch": 0.99, "high": 0.995},
        ],
        "weight_multipliers": [0.75, 1.25],
        "include_equal_weight_stress": True,
        "component_weights": {
            "load_z": 0.2,
            "pf_z": 0.15,
            "reactive_z": 0.1,
            "current_imbalance_z": 0.1,
            "voltage_imbalance_z": 0.05,
            "i2_loss_z": 0.05,
            "low_pf_exposure_score": 0.2,
            "low_voltage_exposure_score": 0.15,
        },
        "component_clip_min": 0.0,
        "component_clip_max": 6.0,
        "baseline_score_atol": 1e-10,
    }
    config = metadata.get("config")
    if config != expected_config:
        raise AssertionError("sensitivity configuration differs from SENS-001")

    provenance = metadata.get("provenance")
    expected_provenance_fields = {
        "schema_version",
        "generated_at_utc",
        "git",
        "source",
        "generator",
        "analysis_parameters",
        "runtime",
    }
    if not isinstance(provenance, dict) or set(provenance) != expected_provenance_fields:
        raise AssertionError("sensitivity provenance fields differ")
    if provenance.get("schema_version") != 1:
        raise AssertionError("sensitivity provenance must use schema v1")
    if provenance.get("generated_at_utc") != generated_at:
        raise AssertionError("sensitivity metadata and provenance times differ")
    if provenance.get("analysis_parameters") != config:
        raise AssertionError("sensitivity provenance configuration differs")

    git_state = provenance.get("git")
    if not isinstance(git_state, dict) or set(git_state) != {
        "available",
        "commit_sha",
        "dirty",
    }:
        raise AssertionError("sensitivity Git state shape differs")
    if git_state.get("available") is not True:
        raise AssertionError("sensitivity provenance must record a Git checkout")
    recorded_commit = git_state.get("commit_sha")
    if not isinstance(recorded_commit, str) or not re.fullmatch(
        r"[0-9a-f]{40,64}", recorded_commit
    ):
        raise AssertionError("sensitivity provenance Git commit is invalid")
    if not isinstance(git_state.get("dirty"), bool):
        raise AssertionError("sensitivity provenance Git dirty state must be boolean")
    current_commit = run("git", "rev-parse", "HEAD")
    if git_state["dirty"]:
        ancestry = subprocess.run(
            ["git", "merge-base", "--is-ancestor", recorded_commit, current_commit],
            cwd=ROOT,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        if ancestry.returncode != 0:
            raise AssertionError(
                "sensitivity provenance base commit is not an ancestor of HEAD"
            )
    elif recorded_commit != current_commit:
        raise AssertionError("sensitivity clean Git commit differs from HEAD")

    generator = provenance.get("generator")
    if not isinstance(generator, dict) or set(generator) != {
        "version",
        "code_sha256",
        "files",
    }:
        raise AssertionError("sensitivity generator record shape differs")
    if generator.get("version") != "rtu-sensitivity-v1":
        raise AssertionError("sensitivity generator version differs")
    code_files = generator.get("files")
    if not isinstance(code_files, list):
        raise AssertionError("sensitivity generator code files are missing")
    expected_code_paths = (
        "rtu_efficiency_analysis.py",
        "rtu_efficiency_scan.py",
        "rtu_provenance.py",
        "rtu_sensitivity.py",
    )
    if tuple(
        record.get("path") if isinstance(record, dict) else None
        for record in code_files
    ) != expected_code_paths:
        raise AssertionError("sensitivity generator code paths or order differ")
    canonical_code_records: list[dict[str, str]] = []
    for record in code_files:
        if not isinstance(record, dict) or set(record) != {"path", "sha256"}:
            raise AssertionError("sensitivity generator contains an invalid code record")
        code_path = ROOT / record["path"]
        digest = _sensitivity_sha256(
            record.get("sha256"), label=f"{record['path']} code hash"
        )
        if not code_path.is_file() or sha256(code_path) != digest:
            raise AssertionError(
                f"sensitivity generator code hash is stale: {record['path']}"
            )
        canonical_code_records.append({"path": record["path"], "sha256": digest})
    expected_code_sha = hashlib.sha256(
        json.dumps(
            canonical_code_records,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        ).encode("utf-8")
    ).hexdigest()
    if generator.get("code_sha256") != expected_code_sha:
        raise AssertionError("sensitivity combined generator code hash differs")

    runtime = provenance.get("runtime")
    if not isinstance(runtime, dict) or set(runtime) != {"python", "packages"}:
        raise AssertionError("sensitivity runtime shape differs")
    if not re.fullmatch(r"\d+\.\d+\.\d+", str(runtime.get("python", ""))):
        raise AssertionError("sensitivity Python version is invalid")
    packages = runtime.get("packages")
    if not isinstance(packages, dict) or set(packages) != {"numpy", "pandas"}:
        raise AssertionError("sensitivity runtime must bind numpy and pandas")
    if any(not isinstance(value, str) or not value for value in packages.values()):
        raise AssertionError("sensitivity package version is invalid")

    analysis_metadata_path = ROOT / "rtu_efficiency_outputs/analysis_metadata.json"
    analysis_metadata = json.loads(
        analysis_metadata_path.read_text(encoding="utf-8")
    )
    upstream = metadata.get("upstream")
    expected_upstream_fields = {
        "analysis_code_version",
        "analysis_config",
        "analysis_metadata",
        "raw_source",
        "scan_cache_fingerprint",
        "scored_windows",
        "unit_config",
    }
    if not isinstance(upstream, dict) or set(upstream) != expected_upstream_fields:
        raise AssertionError("sensitivity upstream binding fields differ")
    if upstream.get("analysis_code_version") != analysis_metadata.get(
        "analysis_code_version"
    ):
        raise AssertionError("sensitivity upstream analysis version differs")
    if upstream.get("analysis_code_version") != "rtu-efficiency-post-scan-v1":
        raise AssertionError("sensitivity requires the canonical post-scan analysis")
    analysis_generator = analysis_metadata.get("generator")
    expected_analysis_generator = {
        "path": "rtu_efficiency_analysis.py",
        "sha256": sha256(ROOT / "rtu_efficiency_analysis.py"),
    }
    if analysis_generator != expected_analysis_generator:
        raise AssertionError(
            "sensitivity upstream analysis generator differs from current code"
        )
    if upstream.get("analysis_config") != analysis_metadata.get("analysis_config"):
        raise AssertionError("sensitivity upstream analysis config differs")
    if upstream.get("unit_config") != analysis_metadata.get("unit_config"):
        raise AssertionError("sensitivity upstream unit config differs")
    if upstream.get("raw_source") != analysis_metadata.get("source"):
        raise AssertionError("sensitivity upstream raw-source provenance differs")
    if upstream.get("scan_cache_fingerprint") != analysis_metadata.get(
        "scan_cache_fingerprint"
    ):
        raise AssertionError("sensitivity upstream scan fingerprint differs")
    scan_fingerprint = _sensitivity_sha256(
        upstream.get("scan_cache_fingerprint"), label="sensitivity scan fingerprint"
    )

    expected_analysis_record = {
        "path": analysis_metadata_path.name,
        "bytes": analysis_metadata_path.stat().st_size,
        "sha256": sha256(analysis_metadata_path),
    }
    analysis_record = _sensitivity_artifact_record(
        upstream.get("analysis_metadata"),
        name="analysis_metadata.json",
        include_rows=False,
    )
    if analysis_record != expected_analysis_record:
        raise AssertionError("sensitivity analysis-metadata source record is stale")

    analysis_artifacts = analysis_metadata.get("artifacts")
    if not isinstance(analysis_artifacts, dict):
        raise AssertionError("canonical analysis artifact records are missing")
    scored_record = _sensitivity_artifact_record(
        upstream.get("scored_windows"),
        name="scored_15min_windows.csv",
        include_rows=True,
    )
    if scored_record != analysis_artifacts.get("scored_15min_windows.csv"):
        raise AssertionError("sensitivity scored-window record differs from analysis metadata")

    source = provenance.get("source")
    if not isinstance(source, dict) or set(source) != {
        "file_name",
        "size_bytes",
        "sha256",
    }:
        raise AssertionError("sensitivity provenance source shape differs")
    expected_provenance_source = {
        "file_name": "scored_15min_windows.csv",
        "size_bytes": scored_record["bytes"],
        "sha256": scored_record["sha256"],
    }
    if source != expected_provenance_source:
        raise AssertionError("sensitivity provenance source differs from scored windows")

    scored_path = ROOT / "rtu_efficiency_outputs/scored_15min_windows.csv"
    scored_verified = False
    if scored_path.is_file():
        if csv_artifact_record(scored_path) != scored_record:
            raise AssertionError("local scored-window input differs from sensitivity metadata")
        scored_verified = True
    elif verify_ignored_local:
        raise AssertionError("full sensitivity check requires the local scored-window input")
    tracked_names = {relative(path) for path in tracked_files()}
    scored_relative = "rtu_efficiency_outputs/scored_15min_windows.csv"
    if scored_relative in tracked_names:
        raise AssertionError("private scored-window input must remain ignored")
    ignore_check = subprocess.run(
        ["git", "check-ignore", "--quiet", scored_relative],
        cwd=ROOT,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    if ignore_check.returncode != 0:
        raise AssertionError("Git must ignore the scored-window sensitivity input")

    methods = metadata.get("methods")
    expected_method_fields = {
        "baseline_score",
        "equipment_score",
        "rank_method",
        "rank_shift",
        "scenario_grid",
        "tie_break",
        "top_set_overlap",
        "raw_scan_threshold_sensitivity",
        "frozen_scan_thresholds",
    }
    if not isinstance(methods, dict) or set(methods) != expected_method_fields:
        raise AssertionError("sensitivity method contract fields differ")
    if methods.get("raw_scan_threshold_sensitivity") is not False:
        raise AssertionError("sensitivity must keep raw scan thresholds fixed")
    scan_contract = upstream["analysis_config"].get("scan_contract")
    if not isinstance(scan_contract, dict) or methods.get(
        "frozen_scan_thresholds"
    ) != scan_contract.get("thresholds"):
        raise AssertionError("sensitivity frozen scan thresholds differ")
    if methods.get("tie_break") != (
        "score descending, equipment alias ascending, window_start ascending"
    ):
        raise AssertionError("sensitivity deterministic tie-break differs")

    privacy = metadata.get("privacy")
    expected_privacy_fields = {
        "equipment_alias_strategy",
        "equipment_alias_count",
        "alias_scope",
        "anonymous_or_linkage_safe",
        "exports_raw_equipment_names",
        "exports_window_timestamps",
        "repository_context_linkability",
        "public_release_safe",
    }
    if not isinstance(privacy, dict) or set(privacy) != expected_privacy_fields:
        raise AssertionError("sensitivity privacy contract fields differ")
    if privacy.get("equipment_alias_strategy") != "sorted-private-name-to-EQ-index":
        raise AssertionError("sensitivity equipment alias strategy differs")
    if privacy.get("alias_scope") != "output-local pseudonymization":
        raise AssertionError("sensitivity alias scope differs")
    if privacy.get("anonymous_or_linkage_safe") is not False:
        raise AssertionError("sensitivity aliases must not claim anonymity")
    if privacy.get("exports_raw_equipment_names") is not False or privacy.get(
        "exports_window_timestamps"
    ) is not False:
        raise AssertionError("sensitivity outputs may expose private row identifiers")
    if privacy.get("repository_context_linkability") is not True:
        raise AssertionError("sensitivity must disclose repository-context linkage")
    if privacy.get("public_release_safe") is not False:
        raise AssertionError("sensitivity must not claim public-release safety")

    interpretation = metadata.get("interpretation")
    if not isinstance(interpretation, dict) or set(interpretation) != {
        "scope",
        "caveat",
        "upstream_measurement_thresholds_varied",
    }:
        raise AssertionError("sensitivity interpretation contract fields differ")
    if interpretation.get("scope") != "label-free ranking stability" or (
        interpretation.get("upstream_measurement_thresholds_varied") is not False
    ):
        raise AssertionError("sensitivity interpretation scope differs")
    caveat = interpretation.get("caveat")
    required_caveat_fragments = (
        "ranking stability only",
        "does not estimate accuracy",
        "false-positive rate",
        "fault probability",
        "energy efficiency",
        "standards compliance",
        "thresholds remain fixed",
        "post-scan component weights",
        "output-local pseudonyms",
        "not anonymous or linkage-safe",
        "not approved for public release",
    )
    if not isinstance(caveat, str) or any(
        fragment not in caveat for fragment in required_caveat_fragments
    ):
        raise AssertionError("sensitivity metadata omits required caveats")

    for value in _sensitivity_json_strings(metadata):
        if value.startswith(("/", "~")) or re.match(r"^[A-Za-z]:[\\/]", value):
            raise AssertionError("sensitivity metadata contains an absolute local path")

    artifacts = metadata.get("artifacts")
    if not isinstance(artifacts, dict) or set(artifacts) != set(
        EXPECTED_SENSITIVITY_ARTIFACTS
    ):
        raise AssertionError("sensitivity metadata must record exactly five artifacts")
    table_rows: dict[str, list[dict[str, str]]] = {}
    for name, columns in EXPECTED_SENSITIVITY_ARTIFACTS.items():
        path = output_dir / name
        include_rows = columns is not None
        record = _sensitivity_artifact_record(
            artifacts.get(name), name=name, include_rows=include_rows
        )
        if not path.is_file():
            raise AssertionError(f"sensitivity artifact is missing: {name}")
        actual_record: dict[str, object]
        if include_rows:
            actual_record = csv_artifact_record(path)
        else:
            actual_record = {
                "path": name,
                "bytes": path.stat().st_size,
                "sha256": sha256(path),
            }
        if actual_record != record:
            raise AssertionError(f"sensitivity artifact differs from metadata: {name}")
        if columns is not None:
            rows = _read_sensitivity_csv(path, columns=columns)
            if len(rows) != record["rows"]:
                raise AssertionError(f"sensitivity parsed row count differs: {name}")
            table_rows[name] = rows

    results = metadata.get("results")
    expected_result_fields = {
        "input_rows",
        "weight_scenarios",
        "decision_scenarios",
        "equipment_aliases",
        "minimum_nonbaseline_spearman",
        "minimum_nonbaseline_top_k_jaccard",
        "minimum_local_weight_spearman",
        "minimum_local_weight_top_k_jaccard",
        "minimum_local_weight_top_1pct_jaccard",
        "maximum_local_weight_p95_normalized_rank_shift",
        "maximum_equipment_rank_range",
    }
    if not isinstance(results, dict) or set(results) != expected_result_fields:
        raise AssertionError("sensitivity result summary fields differ")
    for field in (
        "input_rows",
        "weight_scenarios",
        "decision_scenarios",
        "equipment_aliases",
        "maximum_equipment_rank_range",
    ):
        if (
            not isinstance(results.get(field), int)
            or isinstance(results[field], bool)
            or results[field] < 0
        ):
            raise AssertionError(f"sensitivity result count is invalid: {field}")
    if results["input_rows"] != scored_record["rows"] or results["input_rows"] <= 0:
        raise AssertionError("sensitivity input rows differ from scored-window metadata")
    if privacy.get("equipment_alias_count") != results["equipment_aliases"]:
        raise AssertionError("sensitivity privacy and result alias counts differ")

    weight_rows = table_rows["weight_scenario_summary.csv"]
    decision_rows = table_rows["decision_threshold_summary.csv"]
    equipment_rows = table_rows["equipment_scenario_ranks.csv"]
    stability_rows = table_rows["equipment_rank_stability.csv"]
    multipliers = tuple(float(value) for value in config["weight_multipliers"])
    base_weights = [
        float(config["component_weights"][name])
        for name in SENSITIVITY_COMPONENT_COLUMNS
    ]
    scenario_specs: list[tuple[str, str, str, float, list[float]]] = [
        ("baseline", "baseline", "baseline", 1.0, base_weights)
    ]
    for index, component in enumerate(SENSITIVITY_COMPONENT_COLUMNS):
        for multiplier in multipliers:
            expected_weights = list(base_weights)
            expected_weights[index] *= multiplier
            total = sum(expected_weights)
            expected_weights = [value / total for value in expected_weights]
            scenario_specs.append(
                (
                    f"{component}_x{_sensitivity_factor_token(multiplier)}",
                    "local_weight",
                    component,
                    multiplier,
                    expected_weights,
                )
            )
    if config["include_equal_weight_stress"]:
        scenario_specs.append(
            (
                "equal_weight_stress",
                "structural_stress",
                "all_components",
                1.0,
                [1.0 / len(SENSITIVITY_COMPONENT_COLUMNS)]
                * len(SENSITIVITY_COMPONENT_COLUMNS),
            )
        )
    expected_scenario_ids = [spec[0] for spec in scenario_specs]
    if [row["scenario_id"] for row in weight_rows] != expected_scenario_ids:
        raise AssertionError("sensitivity weight scenarios are missing or unsorted")
    if len(set(expected_scenario_ids)) != len(weight_rows):
        raise AssertionError("sensitivity weight scenario identities are not unique")

    input_rows = results["input_rows"]
    expected_top_k = min(config["top_k"], input_rows)
    expected_top_1pct = max(1, math.ceil(input_rows * 0.01))
    weight_values: list[dict[str, float]] = []
    for row, spec in zip(weight_rows, scenario_specs, strict=True):
        scenario_id, scenario_type, changed_component, multiplier, expected_weights = spec
        label = f"weight scenario {scenario_id}"
        if row["scenario_type"] != scenario_type or row["changed_component"] != changed_component:
            raise AssertionError(f"{label} classification differs")
        _sensitivity_close(
            _sensitivity_float(row, "weight_multiplier", label=label),
            multiplier,
            label=f"{label} multiplier",
        )
        parsed: dict[str, float] = {}
        for column in SENSITIVITY_WEIGHT_COLUMNS[3:]:
            parsed[column] = _sensitivity_float(row, column, label=label)
        for component, expected_weight in zip(
            SENSITIVITY_COMPONENT_COLUMNS, expected_weights, strict=True
        ):
            _sensitivity_close(
                parsed[f"weight_{component}"],
                expected_weight,
                label=f"{label} {component} weight",
            )
        _sensitivity_close(
            sum(parsed[f"weight_{name}"] for name in SENSITIVITY_COMPONENT_COLUMNS),
            1.0,
            label=f"{label} normalized weight sum",
        )
        top_k = _sensitivity_int(row, "top_k", label=label)
        top_k_overlap = _sensitivity_int(row, "top_k_overlap_count", label=label)
        top_1pct = _sensitivity_int(row, "top_1pct_count", label=label)
        top_1pct_overlap = _sensitivity_int(
            row, "top_1pct_overlap_count", label=label
        )
        if top_k != expected_top_k or top_1pct != expected_top_1pct:
            raise AssertionError(f"{label} top-set sizes differ")
        if not 0 <= top_k_overlap <= top_k or not 0 <= top_1pct_overlap <= top_1pct:
            raise AssertionError(f"{label} top-set overlap is outside bounds")
        expected_top_k_jaccard = top_k_overlap / (2 * top_k - top_k_overlap)
        expected_top_1pct_jaccard = top_1pct_overlap / (
            2 * top_1pct - top_1pct_overlap
        )
        _sensitivity_close(
            parsed["top_k_jaccard_vs_baseline"],
            expected_top_k_jaccard,
            label=f"{label} top-k Jaccard",
        )
        _sensitivity_close(
            parsed["top_1pct_jaccard_vs_baseline"],
            expected_top_1pct_jaccard,
            label=f"{label} top-1pct Jaccard",
        )
        if not -1 <= parsed["window_spearman_vs_baseline"] <= 1:
            raise AssertionError(f"{label} Spearman is outside bounds")
        if not 0 <= parsed["median_abs_normalized_rank_shift"] <= parsed[
            "p95_abs_normalized_rank_shift"
        ] <= 1:
            raise AssertionError(f"{label} normalized rank shifts are invalid")
        if parsed["risk_std"] < 0 or not (
            parsed["risk_min"] <= parsed["risk_mean"] <= parsed["risk_max"]
        ):
            raise AssertionError(f"{label} risk summary is invalid")
        weight_values.append(parsed)

    baseline_weights = weight_values[0]
    for field, expected in (
        ("window_spearman_vs_baseline", 1.0),
        ("median_abs_normalized_rank_shift", 0.0),
        ("p95_abs_normalized_rank_shift", 0.0),
        ("top_k_jaccard_vs_baseline", 1.0),
        ("top_1pct_jaccard_vs_baseline", 1.0),
    ):
        _sensitivity_close(
            baseline_weights[field], expected, label=f"baseline {field}"
        )
    if _sensitivity_int(weight_rows[0], "top_k_overlap_count", label="baseline") != expected_top_k:
        raise AssertionError("baseline top-k overlap must be exact")
    if _sensitivity_int(weight_rows[0], "top_1pct_overlap_count", label="baseline") != expected_top_1pct:
        raise AssertionError("baseline top-1pct overlap must be exact")

    decision_pairs = [
        (float(pair["watch"]), float(pair["high"]))
        for pair in config["decision_quantiles"]
    ]
    expected_decision_ids = [
        f"watch_{_sensitivity_factor_token(watch)}_high_{_sensitivity_factor_token(high)}"
        for watch, high in decision_pairs
    ]
    if [row["scenario_id"] for row in decision_rows] != expected_decision_ids:
        raise AssertionError("sensitivity decision scenarios are missing or unsorted")
    parsed_decisions: list[dict[str, float]] = []
    for row, pair in zip(decision_rows, decision_pairs, strict=True):
        label = f"decision scenario {row['scenario_id']}"
        parsed = {
            column: _sensitivity_float(row, column, label=label)
            for column in SENSITIVITY_DECISION_COLUMNS[1:]
        }
        _sensitivity_close(parsed["watch_quantile"], pair[0], label=f"{label} watch quantile")
        _sensitivity_close(parsed["high_quantile"], pair[1], label=f"{label} high quantile")
        if parsed["watch_threshold"] > parsed["high_threshold"]:
            raise AssertionError(f"{label} thresholds are reversed")
        watch_count = _sensitivity_int(row, "watch_count", label=label)
        high_count = _sensitivity_int(row, "high_count", label=label)
        if not 0 <= high_count <= watch_count <= input_rows:
            raise AssertionError(f"{label} decision counts are invalid")
        for column in ("watch_jaccard_vs_baseline", "high_jaccard_vs_baseline"):
            if not 0 <= parsed[column] <= 1:
                raise AssertionError(f"{label} {column} is outside bounds")
        parsed_decisions.append(parsed)

    baseline_pair = (
        float(upstream["analysis_config"]["risk_watch_quantile"]),
        float(upstream["analysis_config"]["risk_high_quantile"]),
    )
    if baseline_pair not in decision_pairs:
        raise AssertionError("sensitivity decision grid omits the upstream baseline")
    baseline_decision_index = decision_pairs.index(baseline_pair)
    baseline_decision_row = decision_rows[baseline_decision_index]
    baseline_watch_count = _sensitivity_int(
        baseline_decision_row, "watch_count", label="baseline decision"
    )
    baseline_high_count = _sensitivity_int(
        baseline_decision_row, "high_count", label="baseline decision"
    )
    for row, parsed in zip(decision_rows, parsed_decisions, strict=True):
        label = f"decision scenario {row['scenario_id']}"
        for prefix, baseline_count in (
            ("watch", baseline_watch_count),
            ("high", baseline_high_count),
        ):
            count = _sensitivity_int(row, f"{prefix}_count", label=label)
            overlap = _sensitivity_int(
                row, f"{prefix}_overlap_count", label=label
            )
            if not 0 <= overlap <= min(count, baseline_count):
                raise AssertionError(f"{label} {prefix} overlap is outside bounds")
            union = count + baseline_count - overlap
            expected_jaccard = 1.0 if union == 0 else overlap / union
            _sensitivity_close(
                parsed[f"{prefix}_jaccard_vs_baseline"],
                expected_jaccard,
                label=f"{label} {prefix} Jaccard",
            )
    for field in ("watch", "high"):
        if _sensitivity_int(
            baseline_decision_row, f"{field}_overlap_count", label="baseline decision"
        ) != _sensitivity_int(
            baseline_decision_row, f"{field}_count", label="baseline decision"
        ):
            raise AssertionError(f"baseline decision {field} overlap must be exact")
        _sensitivity_close(
            parsed_decisions[baseline_decision_index][
                f"{field}_jaccard_vs_baseline"
            ],
            1.0,
            label=f"baseline decision {field} Jaccard",
        )

    equipment_count = results["equipment_aliases"]
    if equipment_count <= 0:
        raise AssertionError("sensitivity equipment alias count must be positive")
    expected_aliases = [
        f"EQ-{index:02d}" for index in range(1, equipment_count + 1)
    ]
    if len(equipment_rows) != len(scenario_specs) * equipment_count:
        raise AssertionError("sensitivity equipment scenario row count differs")
    equipment_by_key: dict[tuple[str, str], tuple[int, float]] = {}
    for scenario_index, scenario_id in enumerate(expected_scenario_ids):
        start = scenario_index * equipment_count
        group = equipment_rows[start : start + equipment_count]
        if any(row["scenario_id"] != scenario_id for row in group):
            raise AssertionError(
                f"sensitivity equipment scenarios are unsorted: {scenario_id}"
            )
        ranks = [
            _sensitivity_int(row, "rank", label=f"equipment scenario {scenario_id}")
            for row in group
        ]
        if ranks != list(range(1, equipment_count + 1)):
            raise AssertionError(f"equipment ranks differ: {scenario_id}")
        aliases = [row["equipment_alias"] for row in group]
        if sorted(aliases) != expected_aliases or any(
            not re.fullmatch(r"EQ-\d{2}", alias) for alias in aliases
        ):
            raise AssertionError(
                f"equipment aliases do not follow the output-local format: {scenario_id}"
            )
        scores = [
            _sensitivity_float(
                row, "tail_mean_score", label=f"equipment scenario {scenario_id}"
            )
            for row in group
        ]
        expected_order = sorted(
            range(equipment_count), key=lambda index: (-scores[index], aliases[index])
        )
        if expected_order != list(range(equipment_count)):
            raise AssertionError(
                f"equipment scores do not follow deterministic rank order: {scenario_id}"
            )
        for row, rank, score in zip(group, ranks, scores, strict=True):
            _sensitivity_close(
                _sensitivity_float(
                    row, "tail_quantile", label=f"equipment scenario {scenario_id}"
                ),
                config["equipment_tail_quantile"],
                label=f"equipment tail quantile {scenario_id}",
            )
            key = (scenario_id, row["equipment_alias"])
            if key in equipment_by_key:
                raise AssertionError(f"duplicate equipment scenario key: {key}")
            equipment_by_key[key] = (rank, score)

    if [row["equipment_alias"] for row in stability_rows] != expected_aliases:
        raise AssertionError("equipment stability rows are not alias-sorted")
    for row in stability_rows:
        alias = row["equipment_alias"]
        label = f"equipment stability {alias}"
        ranks = [
            equipment_by_key[(scenario_id, alias)][0]
            for scenario_id in expected_scenario_ids
        ]
        scores = [
            equipment_by_key[(scenario_id, alias)][1]
            for scenario_id in expected_scenario_ids
        ]
        scenario_count = _sensitivity_int(row, "scenario_count", label=label)
        baseline_rank = _sensitivity_int(row, "baseline_rank", label=label)
        best_rank = _sensitivity_int(row, "best_rank", label=label)
        worst_rank = _sensitivity_int(row, "worst_rank", label=label)
        rank_range = _sensitivity_int(row, "rank_range", label=label)
        if scenario_count != len(scenario_specs):
            raise AssertionError(f"{label} scenario count differs")
        if (
            baseline_rank != ranks[0]
            or best_rank != min(ranks)
            or worst_rank != max(ranks)
            or rank_range != max(ranks) - min(ranks)
        ):
            raise AssertionError(f"{label} rank summary differs")
        mean_rank = sum(ranks) / len(ranks)
        rank_std = math.sqrt(
            sum((rank - mean_rank) ** 2 for rank in ranks) / len(ranks)
        )
        for column, expected in (
            ("mean_rank", mean_rank),
            ("rank_std", rank_std),
            ("baseline_tail_mean_score", scores[0]),
            ("min_tail_mean_score", min(scores)),
            ("max_tail_mean_score", max(scores)),
        ):
            _sensitivity_close(
                _sensitivity_float(row, column, label=label),
                expected,
                label=f"{label} {column}",
            )

    if results["weight_scenarios"] != len(weight_rows):
        raise AssertionError("sensitivity weight scenario result count differs")
    if results["decision_scenarios"] != len(decision_rows):
        raise AssertionError("sensitivity decision scenario result count differs")
    local_indices = [
        index
        for index, row in enumerate(weight_rows)
        if row["scenario_type"] == "local_weight"
    ]
    nonbaseline_indices = list(range(1, len(weight_rows)))
    expected_results = {
        "minimum_nonbaseline_spearman": min(
            weight_values[index]["window_spearman_vs_baseline"]
            for index in nonbaseline_indices
        ),
        "minimum_nonbaseline_top_k_jaccard": min(
            weight_values[index]["top_k_jaccard_vs_baseline"]
            for index in nonbaseline_indices
        ),
        "minimum_local_weight_spearman": min(
            weight_values[index]["window_spearman_vs_baseline"]
            for index in local_indices
        ),
        "minimum_local_weight_top_k_jaccard": min(
            weight_values[index]["top_k_jaccard_vs_baseline"]
            for index in local_indices
        ),
        "minimum_local_weight_top_1pct_jaccard": min(
            weight_values[index]["top_1pct_jaccard_vs_baseline"]
            for index in local_indices
        ),
        "maximum_local_weight_p95_normalized_rank_shift": max(
            weight_values[index]["p95_abs_normalized_rank_shift"]
            for index in local_indices
        ),
        "maximum_equipment_rank_range": max(
            _sensitivity_int(row, "rank_range", label="equipment stability")
            for row in stability_rows
        ),
    }
    for field, expected in expected_results.items():
        if field == "maximum_equipment_rank_range":
            if results[field] != expected:
                raise AssertionError(f"sensitivity result summary differs: {field}")
        else:
            _sensitivity_close(results[field], expected, label=f"result {field}")

    report = (output_dir / "SENSITIVITY_REPORT.md").read_text(encoding="utf-8")
    required_report_fragments = (
        "순위 안정성 평가",
        "0.75×/1.25×",
        "top-50 Jaccard",
        "false-positive rate",
        "PF·전압 임계값은 고정",
        "EQ-01",
        "규격 위반",
        "익명화가 아니라",
        "저장소 문맥에서는 역연결 가능",
        "공개 배포용으로 승인되지 않았다",
    )
    if any(fragment not in report for fragment in required_report_fragments):
        raise AssertionError("sensitivity report omits required metrics or caveats")

    fingerprint_payload = {
        "schema_version": metadata["schema_version"],
        "code_version": metadata["sensitivity_code_version"],
        "generator_code_sha256": generator["code_sha256"],
        "runtime": runtime,
        "source": {
            "analysis_code_version": upstream["analysis_code_version"],
            "raw_source_sha256": upstream["raw_source"]["sha256"],
            "scan_cache_fingerprint": scan_fingerprint,
            "scored_windows_sha256": scored_record["sha256"],
        },
        "analysis_config": upstream["analysis_config"],
        "unit_config": upstream["unit_config"],
        "config": config,
        "methods": methods,
        "privacy": privacy,
    }
    fingerprint = _sensitivity_sha256(
        metadata.get("sensitivity_fingerprint"), label="sensitivity fingerprint"
    )
    if canonical_json_fingerprint(fingerprint_payload) != fingerprint:
        raise AssertionError("sensitivity fingerprint differs from canonical inputs")

    scored_detail = (
        "local ignored scored-window hash/rows verified"
        if scored_verified
        else "CI-safe scored-window content check skipped because input is absent"
    )
    return (
        "SENS-001 code/source/fingerprint/config/pseudonymization and five artifacts agree; "
        "CSV schema/finite/sort/baseline/caveat invariants pass; "
        "initial SH snapshot and SH-to-EX stale-writer revalidation plus "
        f"metadata-last commit are static; {scored_detail}"
    )


def check_anomaly_cache_contract(*, require_private_file: bool) -> str:
    notebook = json.loads(
        (ROOT / "RTU_Power_Efficiency_Analysis.ipynb").read_text(encoding="utf-8")
    )
    notebook_source = "\n".join(
        "".join(cell.get("source", [])) for cell in notebook["cells"]
    )
    scanner_source = (ROOT / "rtu_efficiency_scan.py").read_text(encoding="utf-8")
    analysis_source = (ROOT / "rtu_efficiency_analysis.py").read_text(
        encoding="utf-8"
    )
    combined_source = scanner_source + "\n" + analysis_source + "\n" + notebook_source
    forbidden = (
        "anomaly_parts: list[pd.DataFrame]",
        "combine_anomaly_parts(anomaly_parts)",
        "anomalies.to_csv(ANOMALY_CACHE",
        "pd.read_csv(ANOMALY_CACHE)",
    )
    present = [pattern for pattern in forbidden if pattern in combined_source]
    if present:
        raise AssertionError(f"unbounded anomaly-cache patterns remain: {present}")
    scanner_required = (
        "StreamingAnomalyCsvSink(",
        "max_rows=config.anomaly_cache_max_rows",
        "read_anomaly_csv(",
        '"row_anomaly_cache": {',
        "anomaly_sink.abort()",
    )
    analysis_required = (
        "build_monthly_anomaly_exposure(scan_result.windows)",
        'low_pf_rows=("low_pf_count", "sum")',
        'low_voltage_rows=("low_voltage_count", "sum")',
        'run_summary["source_matched_rows"]',
        'run_summary["source_cached_rows"]',
        'run_summary["source_truncated"]',
    )
    missing = [
        f"scanner:{pattern}"
        for pattern in scanner_required
        if pattern not in scanner_source
    ] + [
        f"analysis:{pattern}"
        for pattern in analysis_required
        if pattern not in analysis_source
    ]
    if missing:
        raise AssertionError(f"bounded anomaly-cache wiring is incomplete: {missing}")

    metadata = json.loads(
        (ROOT / "rtu_efficiency_outputs/scan_metadata.json").read_text(
            encoding="utf-8"
        )
    )
    cache_info = metadata.get("row_anomaly_cache")
    required_fields = {
        "schema_version",
        "mode",
        "retention_policy",
        "max_rows",
        "matched_rows",
        "cached_rows",
        "dropped_rows",
        "truncated",
        "peak_buffer_rows",
        "chunks_seen",
        "chunks_written",
        "file_size_bytes",
        "sha256",
    }
    if not isinstance(cache_info, dict) or set(cache_info) != required_fields:
        raise AssertionError("row anomaly cache metadata fields differ")
    expected_policy = {
        "schema_version": 1,
        "mode": "bounded_streaming_csv",
        "retention_policy": "source_order_head",
        "max_rows": 100_000,
        "matched_rows": 64_963,
        "cached_rows": 64_963,
        "dropped_rows": 0,
        "truncated": False,
    }
    for key, expected in expected_policy.items():
        if cache_info.get(key) != expected:
            raise AssertionError(
                f"row anomaly cache {key} {cache_info.get(key)!r} != {expected!r}"
            )
    if metadata.get("row_anomaly_rows") != cache_info["matched_rows"]:
        raise AssertionError("row_anomaly_rows must equal exact matched_rows")
    if cache_info["matched_rows"] != (
        cache_info["cached_rows"] + cache_info["dropped_rows"]
    ):
        raise AssertionError("matched_rows must equal cached_rows plus dropped_rows")
    if not (
        0 < cache_info["peak_buffer_rows"] <= min(600_000, cache_info["max_rows"])
    ):
        raise AssertionError("row anomaly peak buffer is outside the configured bound")
    if not (
        0 < cache_info["chunks_written"] <= cache_info["chunks_seen"]
        == math.ceil(metadata["rows"] / 600_000)
    ):
        raise AssertionError("row anomaly chunk counters differ from the full scan")
    quality = metadata.get("quality_counts", {})
    flag_counts = [
        quality.get("low_pf_rows"),
        quality.get("low_mean_voltage_rows"),
        quality.get("severe_phase_voltage_rows"),
    ]
    if not all(isinstance(value, int) for value in flag_counts):
        raise AssertionError("row anomaly flag counts are incomplete")
    if not max(flag_counts) <= cache_info["matched_rows"] <= sum(flag_counts):
        raise AssertionError("row anomaly union count is inconsistent with flag counts")
    scan_seconds = metadata.get("scan_seconds")
    if not isinstance(scan_seconds, (int, float)) or not math.isfinite(scan_seconds) or scan_seconds <= 0:
        raise AssertionError("detailed scan_seconds must be finite and positive")
    if not re.fullmatch(r"[0-9a-f]{64}", str(cache_info["sha256"])):
        raise AssertionError("row anomaly cache SHA-256 is invalid")
    if not isinstance(cache_info["file_size_bytes"], int) or cache_info["file_size_bytes"] <= 0:
        raise AssertionError("row anomaly cache byte size is invalid")

    cache_artifacts = metadata.get("cache_artifacts")
    expected_artifacts = {
        "window": ("window_15min.csv", 187_213),
        "sample": ("balanced_sample.csv", metadata.get("sample_rows")),
        "anomaly": ("row_level_anomalies.csv", cache_info["cached_rows"]),
        "timestamp": (
            "timestamp_anomalies.csv",
            metadata.get("timestamp_anomaly_rows"),
        ),
    }
    if not isinstance(cache_artifacts, dict) or set(cache_artifacts) != set(expected_artifacts):
        raise AssertionError("detailed cache_artifacts keys differ from the v9 contract")
    for key, (file_name, expected_rows) in expected_artifacts.items():
        record = cache_artifacts.get(key)
        if not isinstance(record, dict) or set(record) != {"path", "bytes", "sha256", "rows"}:
            raise AssertionError(f"cache artifact {key} record shape differs")
        if record["path"] != file_name:
            raise AssertionError(f"cache artifact {key} filename differs")
        if not isinstance(record["bytes"], int) or isinstance(record["bytes"], bool) or record["bytes"] <= 0:
            raise AssertionError(f"cache artifact {key} byte size is invalid")
        if not re.fullmatch(r"[0-9a-f]{64}", str(record["sha256"])):
            raise AssertionError(f"cache artifact {key} SHA-256 is invalid")
        if not isinstance(record["rows"], int) or isinstance(record["rows"], bool) or record["rows"] < 0:
            raise AssertionError(f"cache artifact {key} row count is invalid")
        if record["rows"] != expected_rows:
            raise AssertionError(f"cache artifact {key} row count differs")
    anomaly_artifact = cache_artifacts["anomaly"]
    if (
        anomaly_artifact["bytes"] != cache_info["file_size_bytes"]
        or anomaly_artifact["sha256"] != cache_info["sha256"]
    ):
        raise AssertionError("row anomaly metadata differs from v9 artifact record")

    if require_private_file:
        output_dir = ROOT / "rtu_efficiency_outputs"
        for key, (file_name, _) in expected_artifacts.items():
            artifact_path = output_dir / file_name
            if not artifact_path.is_file():
                raise AssertionError(f"private cache artifact is required for --full: {file_name}")
            actual = {
                "path": artifact_path.name,
                "bytes": artifact_path.stat().st_size,
                "sha256": sha256(artifact_path),
                "rows": count_newlines(artifact_path) - 1,
            }
            if actual != cache_artifacts[key]:
                raise AssertionError(f"private cache artifact differs from metadata: {file_name}")
        anomaly_path = output_dir / "row_level_anomalies.csv"
        with anomaly_path.open(encoding="utf-8", newline="") as stream:
            header = next(csv.reader(stream), [])
        if header != EXPECTED_ANOMALY_COLUMNS:
            raise AssertionError("row anomaly cache header differs from canonical schema")
        file_detail = "; four private CSVs have matching rows/bytes/SHA"
    else:
        file_detail = "; private CSV content check deferred to --full"
    return (
        "bounded source-order anomaly cache keeps 64,963/100,000 rows, "
        "records zero drops, and v9 binds four cache artifacts" + file_detail
    )


class EbookHTMLParser(HTMLParser):
    """Collect release-critical links and body figures from generated HTML."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.external_links: list[str] = []
        self.book_figures = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attributes = dict(attrs)
        if tag == "a":
            target = attributes.get("href") or ""
            if urllib.parse.urlsplit(target).scheme.lower() in {"http", "https"}:
                self.external_links.append(target)
        elif tag == "figure":
            classes = (attributes.get("class") or "").split()
            if "book-figure" in classes:
                self.book_figures += 1


def canonical_json_fingerprint(payload: dict) -> str:
    encoded = json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def checked_artifact_record(record: object, *, label: str) -> tuple[Path, dict]:
    """Validate a manifest artifact record and keep it inside the repository."""

    if not isinstance(record, dict) or set(record) != {"path", "bytes", "sha256"}:
        raise AssertionError(f"{label} is not a canonical artifact record")
    raw_path = record.get("path")
    size = record.get("bytes")
    digest = record.get("sha256")
    if not isinstance(raw_path, str) or not raw_path:
        raise AssertionError(f"{label} has an invalid path")
    if not isinstance(size, int) or isinstance(size, bool) or size < 0:
        raise AssertionError(f"{label} has an invalid byte size")
    if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest):
        raise AssertionError(f"{label} has an invalid SHA-256")

    path = (ROOT / raw_path).resolve()
    try:
        path.relative_to(ROOT.resolve())
    except ValueError as exc:
        raise AssertionError(f"{label} escapes the repository: {raw_path}") from exc
    if not path.is_file():
        raise AssertionError(f"{label} is missing: {raw_path}")
    actual = {
        "path": path.relative_to(ROOT).as_posix(),
        "bytes": path.stat().st_size,
        "sha256": sha256(path),
    }
    if actual != record:
        raise AssertionError(f"{label} differs from current file: {raw_path}")
    return path, actual


def require_empty_page_list(payload: dict, name: str) -> None:
    if name not in payload:
        raise AssertionError(f"ebook QA is missing {name}")
    value = payload[name]
    if not isinstance(value, list):
        raise AssertionError(f"ebook QA {name} must be a list")
    if value:
        raise AssertionError(f"ebook QA {name} flags pages/items: {value[:20]}")


def check_dashboard() -> str:
    """Validate the bounded, output-local pseudonym dashboard contract."""

    dashboard = ROOT / "dashboard"
    snapshot_path = dashboard / "app/data/dashboard-data.json"
    snapshot_bytes = snapshot_path.read_bytes()
    if not snapshot_bytes or len(snapshot_bytes) > 8 * 1024 * 1024:
        raise AssertionError("dashboard snapshot must be non-empty and at most 8 MiB")
    snapshot_text = snapshot_bytes.decode("utf-8")
    payload = json.loads(snapshot_text)
    expected_sections = {
        "meta",
        "equipment",
        "daily",
        "monthly",
        "topRisk",
        "episodes",
        "earlyLate",
    }
    if set(payload) != expected_sections:
        raise AssertionError("dashboard snapshot sections differ from the contract")

    expected_counts = {
        "equipment": 13,
        "daily": 1_950,
        "monthly": 65,
        "topRisk": 50,
        "episodes": 629,
        "earlyLate": 13,
    }
    actual_counts = {
        key: len(payload[key]) for key in expected_counts
    }
    if actual_counts != expected_counts:
        raise AssertionError(
            f"dashboard snapshot counts differ: {actual_counts}"
        )

    meta = payload["meta"]
    required_meta = {
        "generatedAtUtc",
        "analysisCodeVersion",
        "scanFingerprint",
        "unitMode",
        "equipmentCount",
        "dateStart",
        "dateEnd",
        "sourceArtifacts",
    }
    if set(meta) != required_meta:
        raise AssertionError("dashboard metadata fields differ from the contract")
    if meta["unitMode"] != "unconfirmed/native":
        raise AssertionError("dashboard must preserve the native/unconfirmed unit contract")
    if meta["equipmentCount"] != 13:
        raise AssertionError("dashboard equipment count differs")
    if (meta["dateStart"], meta["dateEnd"]) != (
        "2024-12-01",
        "2025-04-29",
    ):
        raise AssertionError("dashboard date bounds differ")
    if not re.fullmatch(r"[a-f0-9]{64}", meta["scanFingerprint"]):
        raise AssertionError("dashboard scan fingerprint is invalid")

    expected_ids = [f"EQ-{index:02d}" for index in range(1, 14)]
    equipment_ids = [record.get("id") for record in payload["equipment"]]
    if equipment_ids != expected_ids:
        raise AssertionError("dashboard aliases must be stable EQ-01..EQ-13")
    allowed_ids = set(expected_ids)
    for section in ("daily", "monthly", "topRisk", "episodes", "earlyLate"):
        invalid = {
            record.get("equipmentId")
            for record in payload[section]
            if record.get("equipmentId") not in allowed_ids
        }
        if invalid:
            raise AssertionError(f"dashboard {section} has invalid aliases: {invalid}")

    artifact_names = (
        "module_diagnostic_summary.csv",
        "daily_equipment_metrics.csv",
        "monthly_anomaly_exposure.csv",
        "top_risk_windows.csv",
        "persistent_15min_episodes.csv",
        "early_vs_late_30day.csv",
    )
    source_artifacts = meta["sourceArtifacts"]
    if [record.get("basename") for record in source_artifacts] != list(
        artifact_names
    ):
        raise AssertionError("dashboard source artifact order differs")
    analysis_metadata = json.loads(
        (ROOT / "rtu_efficiency_outputs/analysis_metadata.json").read_text(
            encoding="utf-8"
        )
    )
    if meta["analysisCodeVersion"] != analysis_metadata["analysis_code_version"]:
        raise AssertionError("dashboard analysis code version differs")
    if meta["scanFingerprint"] != analysis_metadata["scan_cache_fingerprint"]:
        raise AssertionError("dashboard scan fingerprint differs from analysis metadata")

    for source_record, filename in zip(
        source_artifacts, artifact_names, strict=True
    ):
        analysis_record = analysis_metadata["artifacts"][filename]
        expected_record = {
            "basename": filename,
            "rows": analysis_record["rows"],
            "bytes": analysis_record["bytes"],
            "sha256": analysis_record["sha256"],
        }
        if source_record != expected_record:
            raise AssertionError(f"dashboard metadata differs for {filename}")
        source_path = ROOT / "rtu_efficiency_outputs" / filename
        with source_path.open("r", encoding="utf-8", newline="") as stream:
            row_count = max(sum(1 for _ in csv.reader(stream)) - 1, 0)
        if (
            source_path.stat().st_size != analysis_record["bytes"]
            or row_count != analysis_record["rows"]
            or sha256(source_path) != analysis_record["sha256"]
        ):
            raise AssertionError(f"dashboard source bytes/rows/SHA differ for {filename}")

    module_path = ROOT / "rtu_efficiency_outputs/module_diagnostic_summary.csv"
    with module_path.open("r", encoding="utf-8", newline="") as stream:
        raw_names = [
            record["module(equipment)"] for record in csv.DictReader(stream)
        ]
    leaked_names = [name for name in raw_names if name in snapshot_text]
    if leaked_names:
        raise AssertionError("dashboard snapshot exposes raw equipment names")
    if re.search(
        r"/(?:Users|home|private|tmp|var|etc)/|[A-Za-z]:[\\/]",
        snapshot_text,
    ):
        raise AssertionError("dashboard snapshot exposes an absolute path")

    package = json.loads((dashboard / "package.json").read_text(encoding="utf-8"))
    lock = json.loads((dashboard / "package-lock.json").read_text(encoding="utf-8"))
    if package.get("name") != "last-rtu-diagnostics-dashboard":
        raise AssertionError("dashboard package retains a starter name")
    required_scripts = {
        "sync-data": "node scripts/sync-dashboard-data.mjs",
        "check-data": "node scripts/sync-dashboard-data.mjs --check",
        "predev": "npm run sync-data",
        "prebuild": "npm run sync-data",
        "build": "WRANGLER_LOG_PATH=.wrangler/wrangler.log vinext build",
        "test": "npm run check-data && npm run build && node --test tests/*.test.mjs",
        "lint": "eslint . --ignore-pattern dist --ignore-pattern .next",
    }
    if any(package.get("scripts", {}).get(key) != value for key, value in required_scripts.items()):
        raise AssertionError("dashboard lifecycle does not verify its data snapshot")
    forbidden_packages = {
        "react-loading-skeleton",
        "drizzle-orm",
        "drizzle-kit",
        "tailwindcss",
    }
    installed_direct = set(package.get("dependencies", {})) | set(
        package.get("devDependencies", {})
    )
    if installed_direct & forbidden_packages:
        raise AssertionError("dashboard retains unused starter dependencies")
    expected_overrides = {
        "@babel/core": "7.29.7",
        "js-yaml": "4.3.0",
        "postcss": "8.5.10",
    }
    if package.get("overrides") != expected_overrides:
        raise AssertionError("dashboard security overrides differ")
    lock_packages = lock.get("packages", {})
    locked_versions = {
        "@babel/core": lock_packages.get("node_modules/@babel/core", {}).get("version"),
        "js-yaml": lock_packages.get("node_modules/js-yaml", {}).get("version"),
        "postcss": lock_packages.get("node_modules/postcss", {}).get("version"),
    }
    if locked_versions != expected_overrides:
        raise AssertionError(f"dashboard lockfile security versions differ: {locked_versions}")
    root_lock = lock_packages.get("", {})
    if root_lock.get("name") != package["name"] or lock.get("lockfileVersion") != 3:
        raise AssertionError("dashboard package and lockfile roots differ")

    hosting = json.loads(
        (dashboard / ".openai/hosting.json").read_text(encoding="utf-8")
    )
    if hosting != {"d1": None, "r2": None}:
        raise AssertionError("dashboard must not declare persistence")
    ui_source = "\n".join(
        (dashboard / filename).read_text(encoding="utf-8")
        for filename in (
            "app/page.tsx",
            "app/layout.tsx",
            "app/Dashboard.tsx",
            "app/globals.css",
        )
    )
    required_ui = (
        'lang="ko"',
        "읽기 전용",
        "출력 내부 가명 설비 요약",
        "EQ-##는 익명화 또는 연결 안전한 식별자가 아니며",
        "실제 설비명으로 재연결될 수 있습니다",
        "공개 릴리스·배포 승인을 받은 자료가 아닙니다",
        "에너지 효율, 고장 또는 규정 위반을 확정하지 않습니다",
        'type="date"',
        "최소 위험도",
        "최소 저역률 노출률",
        "<canvas",
        'aria-live="polite"',
        "prefers-reduced-motion: reduce",
    )
    missing_ui = [fragment for fragment in required_ui if fragment not in ui_source]
    if missing_ui:
        raise AssertionError(f"dashboard UI contract is incomplete: {missing_ui}")
    forbidden_ui = (
        "fetch(",
        "localStorage",
        "sessionStorage",
        "document.cookie",
        "chatgpt-auth",
        "codex-preview",
        "SkeletonPreview",
    )
    present_ui = [fragment for fragment in forbidden_ui if fragment in ui_source]
    if present_ui:
        raise AssertionError(f"dashboard is not local/read-only: {present_ui}")

    generator = (dashboard / "scripts/sync-dashboard-data.mjs").read_text(
        encoding="utf-8"
    )
    required_generator = (
        "parseCsvDocument",
        "lstatSync",
        "isSymbolicLink()",
        "assertDashboardPrivacy",
        "checkDashboardData",
        "actual.equals(expected.buffer)",
        "fsyncSync",
        "renameSync",
        'arguments_[0] === "--check"',
        "process.argv[1]",
    )
    missing_generator = [
        fragment for fragment in required_generator if fragment not in generator
    ]
    if missing_generator:
        raise AssertionError(
            f"dashboard generator contract is incomplete: {missing_generator}"
        )
    return (
        f"direct-name-free, output-local pseudonym snapshot {len(snapshot_bytes):,} bytes; "
        "repository-context re-linkage and no-public-release caveats, 13 aliases, "
        "2,720 source rows, six artifact hashes, no-write freshness check, and read-only UI agree"
    )


def check_ebook() -> str:
    book = ROOT / "ebook_archive/RTU_Energy_Analytics_A_to_Z"
    manifest_path = book / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if manifest.get("manifest_schema_version") != 2:
        raise AssertionError("ebook manifest schema must be v2")

    inputs = manifest.get("inputs")
    if not isinstance(inputs, dict) or set(inputs) != {
        "sources",
        "figures",
        "fonts",
        "pipeline",
    }:
        raise AssertionError("ebook manifest inputs are incomplete")
    source_files = manifest.get("source_files")
    figures = manifest.get("figures")
    if (
        not isinstance(source_files, list)
        or len(source_files) != 5
        or len(set(source_files)) != 5
        or set(inputs["sources"]) != set(source_files)
    ):
        raise AssertionError("ebook source list differs from hashed source inputs")
    if not isinstance(figures, list) or len(figures) != 7 or len(set(figures)) != 7:
        raise AssertionError("ebook must declare exactly 7 unique analysis figures")
    if set(inputs["figures"]) != set(figures):
        raise AssertionError("ebook figure list differs from hashed figure inputs")
    if set(inputs["pipeline"]) != {
        "build_ebook.py",
        "audit_render.py",
        "render_pdf_pages.swift",
    }:
        raise AssertionError("ebook pipeline inputs are incomplete")
    if not isinstance(inputs["fonts"], dict) or not inputs["fonts"]:
        raise AssertionError("ebook font inputs are not recorded")

    for group in ("sources", "fonts", "pipeline"):
        if not isinstance(inputs[group], dict):
            raise AssertionError(f"ebook input group {group} must be an object")
        for name, record in inputs[group].items():
            path, _ = checked_artifact_record(record, label=f"ebook input {group}/{name}")
            if group == "sources":
                expected = book / "sources" / name
            elif group == "fonts":
                expected = book / "fonts" / name
            else:
                expected = (
                    book / "sources" / name
                    if name == "build_ebook.py"
                    else book / "qa" / name
                )
            if path != expected.resolve():
                raise AssertionError(f"ebook input {group}/{name} points to the wrong file")
    for name, pair in inputs["figures"].items():
        if not isinstance(pair, dict) or set(pair) != {"canonical", "archive"}:
            raise AssertionError(f"ebook figure input {name} must bind canonical/archive files")
        _, canonical = checked_artifact_record(
            pair["canonical"], label=f"ebook canonical figure {name}"
        )
        _, archived = checked_artifact_record(
            pair["archive"], label=f"ebook archived figure {name}"
        )
        if pair["canonical"]["path"] != f"rtu_efficiency_outputs/figures/{name}":
            raise AssertionError(f"ebook canonical figure path is invalid: {name}")
        if pair["archive"]["path"] != (
            f"ebook_archive/RTU_Energy_Analytics_A_to_Z/figures/{name}"
        ):
            raise AssertionError(f"ebook archived figure path is invalid: {name}")
        if canonical["sha256"] != archived["sha256"]:
            raise AssertionError(f"ebook archived figure is stale: {name}")

    settings = manifest.get("build_settings")
    if not isinstance(settings, dict):
        raise AssertionError("ebook build settings are missing")
    if settings.get("pipeline_version") != "ebook-pipeline-v2":
        raise AssertionError("ebook pipeline version is not v2")
    if settings.get("expected_figures") != 7:
        raise AssertionError("ebook build settings must require 7 figures")
    if settings.get("qa_schema_version") != 2:
        raise AssertionError("ebook build settings must require QA schema v2")
    if settings.get("build_date") != manifest.get("build_date"):
        raise AssertionError("ebook build date differs from manifest")
    manifest_tools = manifest.get("tools")
    if not isinstance(manifest_tools, dict):
        raise AssertionError("ebook renderer/tool versions are missing")
    expected_fingerprint = canonical_json_fingerprint(
        {"inputs": inputs, "settings": settings, "tools": manifest_tools}
    )
    if manifest.get("input_fingerprint") != expected_fingerprint:
        raise AssertionError("ebook canonical input fingerprint differs")

    artifacts = manifest.get("artifacts")
    required_artifacts = {
        "markdown",
        "html",
        "pdf",
        "qa_report",
        "render_metadata",
        "contact_sheets",
    }
    if not isinstance(artifacts, dict) or not required_artifacts.issubset(artifacts):
        raise AssertionError("ebook artifact records are incomplete")
    resolved_artifacts: dict[str, tuple[Path, dict]] = {}
    for name in ("markdown", "html", "pdf", "qa_report", "render_metadata"):
        resolved_artifacts[name] = checked_artifact_record(
            artifacts[name], label=f"ebook artifact {name}"
        )
    contact_records = artifacts["contact_sheets"]
    if not isinstance(contact_records, list) or not contact_records:
        raise AssertionError("ebook contact-sheet artifact records are missing")
    checked_contacts: list[tuple[Path, dict]] = []
    for index, record in enumerate(contact_records, start=1):
        checked_contacts.append(
            checked_artifact_record(record, label=f"ebook contact sheet {index}")
        )

    markdown_path, markdown_record = resolved_artifacts["markdown"]
    html_path, html_record = resolved_artifacts["html"]
    pdf_path, pdf_record = resolved_artifacts["pdf"]
    qa_path, qa_record = resolved_artifacts["qa_report"]
    render_metadata_path, render_metadata_record = resolved_artifacts["render_metadata"]
    expected_source_paths = {
        "markdown": book / "sources" / str(manifest.get("source_markdown", "")),
        "html": book / "sources" / str(manifest.get("source_html", "")),
        "pdf": book / str(manifest.get("pdf", "")),
    }
    for name, expected_path in expected_source_paths.items():
        if resolved_artifacts[name][0] != expected_path.resolve():
            raise AssertionError(f"ebook top-level {name} path differs from artifact record")
    if qa_path != (book / "qa/render_audit.json").resolve():
        raise AssertionError("ebook QA artifact points to the wrong file")
    if render_metadata_path != (book / "qa/render_metadata.json").resolve():
        raise AssertionError("ebook render-metadata artifact points to the wrong file")
    if any(path.parent != (book / "qa/contact_sheets").resolve() for path, _ in checked_contacts):
        raise AssertionError("ebook contact-sheet artifact points outside the QA directory")
    if manifest.get("pdf_bytes") != pdf_record["bytes"]:
        raise AssertionError("ebook top-level PDF byte size differs from artifact record")
    if manifest.get("pdf_sha256") != pdf_record["sha256"]:
        raise AssertionError("ebook top-level PDF SHA-256 differs from artifact record")

    expected_markdown = "\n\n---\n\n".join(
        (book / "sources" / name).read_text(encoding="utf-8").strip()
        for name in source_files
    ) + "\n"
    if markdown_path.read_text(encoding="utf-8") != expected_markdown:
        raise AssertionError("ebook master Markdown differs from the hashed source files")
    if manifest.get("character_count") != len(expected_markdown):
        raise AssertionError("ebook source character count differs from generated Markdown")

    html_text = html_path.read_text(encoding="utf-8")
    parser = EbookHTMLParser()
    parser.feed(html_text)
    if parser.book_figures != 7:
        raise AssertionError(f"generated ebook HTML contains {parser.book_figures} body figures, expected 7")
    if len(parser.external_links) != 12 or len(set(parser.external_links)) != 12:
        raise AssertionError(
            "generated ebook HTML must contain exactly 12 unique external links"
        )
    toc_page_numbers = [
        int(value)
        for value in re.findall(r'class="toc-page-number">(\d+)</span>', html_text)
    ]
    if len(toc_page_numbers) != 70 or any(value < 1 for value in toc_page_numbers):
        raise AssertionError("generated ebook HTML must contain 70 positive TOC page numbers")
    display_math_blocks = expected_markdown.count("\n\\[\n")
    if display_math_blocks != 24 or html_text.count("<math ") != display_math_blocks:
        raise AssertionError("ebook display-math sources are not mapped one-to-one to native MathML")
    for element in ("<mfrac>", "<msub>", "<msubsup>", "<msqrt>"):
        if element not in html_text:
            raise AssertionError(f"ebook native MathML structure is missing: {element}")
    if html_text.count('class="formula-block"') < 60:
        raise AssertionError("ebook formula-like text fences are not using the readable formula style")

    audit = json.loads(qa_path.read_text(encoding="utf-8"))
    if audit.get("qa_schema_version") != 2:
        raise AssertionError("ebook render QA schema must be v2")
    if audit.get("status") != "PASS":
        raise AssertionError(f"ebook render QA did not pass: {audit.get('failed_checks')}")
    checks = audit.get("checks")
    if not isinstance(checks, dict) or not checks or not all(value is True for value in checks.values()):
        raise AssertionError("ebook QA checks are incomplete or contain failures")
    if audit.get("failed_checks") != []:
        raise AssertionError(f"ebook QA contains failed checks: {audit.get('failed_checks')}")
    if audit.get("failures", []) != []:
        raise AssertionError(f"ebook QA contains failures: {audit.get('failures')}")

    pages = audit.get("pages")
    page_metrics = audit.get("page_metrics")
    if not isinstance(pages, int) or isinstance(pages, bool) or pages <= 0:
        raise AssertionError("ebook QA page count is invalid")
    if pages != manifest.get("pdf_pages"):
        raise AssertionError("ebook QA page count differs from manifest")
    if any(value > pages for value in toc_page_numbers):
        raise AssertionError("ebook TOC contains a page number outside the PDF")
    if not isinstance(page_metrics, list) or len(page_metrics) != pages:
        raise AssertionError("ebook QA page metrics are incomplete")
    if [item.get("page") for item in page_metrics] != list(range(1, pages + 1)):
        raise AssertionError("ebook QA page metrics are not contiguous")

    for audit_name, record in (("pdf", pdf_record), ("html", html_record)):
        qa_input = audit.get(audit_name)
        if not isinstance(qa_input, dict):
            raise AssertionError(f"ebook QA {audit_name} input record is missing")
        if qa_input.get("exists") is not True:
            raise AssertionError(f"ebook QA {audit_name} input did not exist during audit")
        if qa_input.get("bytes") != record["bytes"] or qa_input.get("sha256") != record["sha256"]:
            raise AssertionError(f"ebook QA is not bound to the current {audit_name.upper()}")
        if audit.get(f"{audit_name}_bytes") != record["bytes"]:
            raise AssertionError(f"ebook QA top-level {audit_name} byte size differs")
        if audit.get(f"{audit_name}_sha256") != record["sha256"]:
            raise AssertionError(f"ebook QA top-level {audit_name} SHA-256 differs")
    if audit["pdf"].get("label") != manifest.get("pdf"):
        raise AssertionError("ebook QA PDF label differs from manifest")
    if audit["html"].get("label") != f"sources/{manifest.get('source_html')}":
        raise AssertionError("ebook QA HTML label differs from manifest")

    audit_tools = audit.get("tools")
    if not isinstance(audit_tools, dict):
        raise AssertionError("ebook renderer/tool versions are missing")
    for name in ("python", "platform", "chrome", "swift", "pillow"):
        if not manifest_tools.get(name):
            raise AssertionError(f"ebook manifest tool version is missing: {name}")
    if not isinstance(manifest_tools.get("pdf_renderer_flags"), list) or not manifest_tools[
        "pdf_renderer_flags"
    ]:
        raise AssertionError("ebook PDF renderer flags are missing")
    if audit_tools.get("pillow") != manifest_tools.get("pillow"):
        raise AssertionError("ebook Pillow version differs between QA and manifest")
    if audit_tools.get("pdf_renderer") != settings.get("pdf_renderer"):
        raise AssertionError("ebook PDF renderer differs between QA and build settings")
    if settings.get("pdf_renderer") != manifest_tools.get("chrome"):
        raise AssertionError("ebook Chrome version differs from build settings")
    if audit_tools.get("page_renderer") != settings.get("page_renderer"):
        raise AssertionError("ebook page renderer differs between QA and build settings")
    if not audit_tools.get("page_renderer"):
        raise AssertionError("ebook page renderer version is missing")

    rendered_pages_sha = audit.get("rendered_pages_sha256")
    if not isinstance(rendered_pages_sha, str) or not re.fullmatch(
        r"[0-9a-f]{64}", rendered_pages_sha
    ):
        raise AssertionError("ebook rendered-page fingerprint is invalid")

    flagged_lists = (
        "nearly_blank_pages",
        "near_blank_pages",
        "edge_touch_pages",
        "overflow_risk_pages",
        "textless_pages",
        "replacement_glyph_pages",
        "control_glyph_pages",
    )
    for name in flagged_lists:
        require_empty_page_list(audit, name)
    if "glyph_issue_pages" in audit:
        require_empty_page_list(audit, "glyph_issue_pages")
    require_empty_page_list(audit, "link_failures")
    link_failure_details = audit.get("link_failure_details")
    expected_link_failure_keys = {
        "html_unresolved_anchors",
        "html_missing_local_targets",
        "html_invalid_urls",
        "html_bare_unlinked_urls",
        "pdf_invalid_external_urls",
        "html_external_urls_missing_from_pdf",
    }
    if (
        not isinstance(link_failure_details, dict)
        or set(link_failure_details) != expected_link_failure_keys
        or any(
            not isinstance(value, list) or value
            for value in link_failure_details.values()
        )
    ):
        raise AssertionError(
            f"ebook QA contains link failure details: {link_failure_details}"
        )
    if audit.get("link_failure_count") != 0:
        raise AssertionError("ebook QA link failure count is not zero")

    html_audit = audit.get("html_audit")
    pdf_link_audit = audit.get("pdf_link_audit")
    if not isinstance(html_audit, dict) or html_audit.get("figure_count") != 7:
        raise AssertionError("ebook HTML audit must confirm exactly 7 figures")
    if not isinstance(pdf_link_audit, dict):
        raise AssertionError("ebook PDF link audit is missing")

    html_links = html_audit.get("links")
    html_images = html_audit.get("images")
    raw_latex = html_audit.get("raw_latex")
    html_figures = html_audit.get("figures")
    if not isinstance(html_links, dict):
        raise AssertionError("ebook HTML link audit is missing")
    if not isinstance(html_images, dict) or any(
        html_images.get(name) != []
        for name in ("missing_images", "invalid_images", "remote_images")
    ):
        raise AssertionError("ebook HTML image audit contains failures")
    if not isinstance(raw_latex, dict) or raw_latex.get("count") != 0 or raw_latex.get("matches") != []:
        raise AssertionError("ebook HTML contains unrendered LaTeX outside code/style")
    if html_figures != {"count": 7, "expected": 7, "matches_expected": True}:
        raise AssertionError("ebook HTML figure audit does not confirm 7 figures")
    for name in (
        "unresolved_anchors",
        "missing_local_targets",
        "invalid_urls",
        "bare_unlinked_urls",
    ):
        if html_links.get(name) != []:
            raise AssertionError(f"ebook HTML link audit contains {name}")

    if not pdf_link_audit.get("metadata_complete") or not pdf_link_audit.get("totals_match_pages"):
        raise AssertionError("ebook PDF link metadata is incomplete or inconsistent")
    if pdf_link_audit.get("unclassified_annotation_count") != 0:
        raise AssertionError("ebook PDF contains unclassified link annotations")
    for name in (
        "invalid_external_urls",
        "html_external_urls_missing_from_pdf",
        "pdf_external_urls_missing_from_html",
    ):
        if pdf_link_audit.get(name) != []:
            raise AssertionError(f"ebook PDF link audit contains {name}")

    coverage = audit.get("hangul_coverage")
    if not isinstance(coverage, dict) or not isinstance(coverage.get("html_unique_count"), int):
        raise AssertionError("ebook Hangul coverage audit is missing")
    if coverage["html_unique_count"] <= 0 or coverage.get("coverage_ratio") != 1.0:
        raise AssertionError("ebook Hangul glyph coverage is incomplete")
    if coverage.get("declared_count_matches") is not True:
        raise AssertionError("ebook Hangul glyph count differs from renderer metadata")
    if coverage.get("missing_in_pdf") != [] or coverage.get("metadata_errors") != []:
        raise AssertionError("ebook Hangul coverage contains missing glyphs or metadata errors")

    sequence = audit.get("page_sequence")
    if not isinstance(sequence, dict):
        raise AssertionError("ebook rendered-page sequence audit is missing")
    for name in (
        "contiguous",
        "count_matches_expected",
        "numbers_match_expected",
        "metadata_numbers_match",
        "uniform_dimensions",
    ):
        if sequence.get(name) is not True:
            raise AssertionError(f"ebook rendered-page sequence failed: {name}")
    for name in (
        "duplicate_page_numbers",
        "missing_pages",
        "unexpected_pages",
        "invalid_dimension_pages",
        "dimension_mismatches",
        "filename_mismatch_pages",
    ):
        if sequence.get(name) != []:
            raise AssertionError(f"ebook rendered-page sequence contains {name}")
    for name in ("invalid_page_filenames", "page_errors", "contact_sheet_errors"):
        if audit.get(name) != []:
            raise AssertionError(f"ebook render audit contains {name}")

    canonical_page_records = [
        {
            "page": int(item["page"]),
            "filename": str(item["filename"]),
            "bytes": int(item["bytes"]),
            "sha256": str(item["sha256"]),
        }
        for item in sorted(page_metrics, key=lambda item: int(item["page"]))
    ]
    for item in canonical_page_records:
        if item["bytes"] <= 0 or not re.fullmatch(r"[0-9a-f]{64}", item["sha256"]):
            raise AssertionError(f"ebook rendered-page record is invalid: {item['filename']}")
    expected_rendered_pages_sha = hashlib.sha256(
        json.dumps(
            canonical_page_records,
            ensure_ascii=True,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("ascii")
    ).hexdigest()
    if rendered_pages_sha != expected_rendered_pages_sha:
        raise AssertionError("ebook rendered-page fingerprint differs from page metrics")

    render_metadata = audit.get("render_metadata")
    if not isinstance(render_metadata, dict) or render_metadata.get("schema_version") != 1:
        raise AssertionError("ebook render metadata is missing or not schema v1")
    if render_metadata.get("input_pdf_matches") is not True:
        raise AssertionError("ebook render metadata is not bound to the current PDF")
    if render_metadata.get("page_count") != pages or render_metadata.get("errors") != []:
        raise AssertionError("ebook render metadata page count/errors are inconsistent")
    dimension_audit = render_metadata.get("dimension_audit")
    totals_audit = render_metadata.get("totals_audit")
    if not isinstance(dimension_audit, dict) or dimension_audit.get("valid") is not True:
        raise AssertionError("ebook PDF media-dimension metadata is inconsistent")
    if not isinstance(totals_audit, dict) or totals_audit.get("valid") is not True:
        raise AssertionError("ebook PDF aggregate metadata differs from page totals")
    render_metadata_artifact = render_metadata.get("artifact")
    if not isinstance(render_metadata_artifact, dict) or render_metadata_artifact.get("exists") is not True:
        raise AssertionError("ebook PDF renderer metadata artifact was not captured")
    if not re.fullmatch(r"[0-9a-f]{64}", str(render_metadata_artifact.get("sha256", ""))):
        raise AssertionError("ebook PDF renderer metadata artifact SHA-256 is invalid")
    if (
        render_metadata_artifact.get("bytes"),
        render_metadata_artifact.get("sha256"),
    ) != (render_metadata_record["bytes"], render_metadata_record["sha256"]):
        raise AssertionError("ebook QA is not bound to the promoted render metadata")
    metadata_pdf = render_metadata.get("input_pdf")
    if not isinstance(metadata_pdf, dict) or (
        metadata_pdf.get("bytes"), metadata_pdf.get("sha256")
    ) != (pdf_record["bytes"], pdf_record["sha256"]):
        raise AssertionError("ebook PDF renderer metadata differs from the current PDF")
    metadata_totals = render_metadata.get("totals")
    if not isinstance(metadata_totals, dict):
        raise AssertionError("ebook PDF text/link totals are missing")
    if metadata_totals.get("replacement_char_count") != 0:
        raise AssertionError("ebook PDF text contains replacement glyphs")
    if metadata_totals.get("unexpected_control_char_count") != 0:
        raise AssertionError("ebook PDF text contains unexpected control glyphs")
    if metadata_totals.get("unclassified_link_annotation_count") != 0:
        raise AssertionError("ebook PDF metadata contains unclassified links")

    qa_contact_records = audit.get("contact_sheets")
    if not isinstance(qa_contact_records, list) or len(qa_contact_records) != len(checked_contacts):
        raise AssertionError("ebook QA contact sheets differ from manifest")
    manifest_contacts_by_name = {
        path.name: record for path, record in checked_contacts
    }
    expected_next_page = 1
    for qa_contact in qa_contact_records:
        if not isinstance(qa_contact, dict):
            raise AssertionError("ebook QA contact-sheet record is invalid")
        filename = qa_contact.get("filename")
        if filename not in manifest_contacts_by_name:
            raise AssertionError(f"ebook QA contact sheet is unbound: {filename}")
        artifact = manifest_contacts_by_name[filename]
        if qa_contact.get("bytes") != artifact["bytes"] or qa_contact.get("sha256") != artifact["sha256"]:
            raise AssertionError(f"ebook QA contact sheet differs from artifact: {filename}")
        page_start = qa_contact.get("page_start")
        page_end = qa_contact.get("page_end")
        sheet_pages = qa_contact.get("pages")
        if page_start != expected_next_page or not isinstance(page_end, int) or page_end < page_start:
            raise AssertionError(f"ebook contact-sheet page range is invalid: {filename}")
        if sheet_pages != list(range(page_start, page_end + 1)):
            raise AssertionError(f"ebook contact-sheet page sequence is invalid: {filename}")
        expected_next_page = page_end + 1
    if expected_next_page != pages + 1:
        raise AssertionError("ebook contact sheets do not cover every rendered page")

    relations = manifest.get("relations")
    expected_relations = {
        "pdf_input_html_sha256": html_record["sha256"],
        "qa_input_pdf_sha256": pdf_record["sha256"],
        "qa_input_html_sha256": html_record["sha256"],
        "rendered_pages_sha256": rendered_pages_sha,
    }
    if relations != expected_relations:
        raise AssertionError("ebook manifest artifact relations differ from current QA")

    qa_manifest = manifest.get("qa")
    if not isinstance(qa_manifest, dict) or qa_manifest.get("status") != "PASS":
        raise AssertionError("ebook manifest QA status is not PASS")
    if qa_manifest.get("report") != qa_record:
        raise AssertionError("ebook manifest QA report record differs from artifact")
    if qa_manifest.get("contact_sheets") != contact_records:
        raise AssertionError("ebook manifest contact-sheet records differ from artifacts")
    for name in (
        "nearly_blank_pages",
        "edge_touch_pages",
        "overflow_risk_pages",
        "glyph_issue_pages",
        "link_failures",
    ):
        if qa_manifest.get(name) != audit.get(name, []):
            raise AssertionError(f"ebook manifest QA summary differs for {name}")
    if qa_manifest.get("min_ink_ratio") != audit.get("min_ink_ratio"):
        raise AssertionError("ebook manifest minimum ink ratio differs from QA")
    if qa_manifest.get("max_ink_ratio") != audit.get("max_ink_ratio"):
        raise AssertionError("ebook manifest maximum ink ratio differs from QA")
    if qa_manifest.get("link_failure_count") != audit.get("link_failure_count"):
        raise AssertionError("ebook manifest link failure count differs from QA")

    visual_summary = qa_manifest.get("visual_review")
    visual_record = artifacts.get("visual_review")
    if not isinstance(visual_summary, dict) or visual_summary.get("status") != "PASS":
        raise AssertionError("ebook visual contact-sheet review is not PASS")
    if not isinstance(visual_record, dict) or visual_summary.get("evidence") != visual_record:
        raise AssertionError("ebook visual review evidence is missing from artifacts")
    visual_path, visual_record = checked_artifact_record(
        visual_record, label="ebook visual review evidence"
    )
    if visual_path != (book / "qa/visual_review.json").resolve():
        raise AssertionError("ebook visual review evidence points to the wrong file")
    review = json.loads(visual_path.read_text(encoding="utf-8"))
    if review.get("visual_review_schema_version") != 1 or review.get("status") != "PASS":
        raise AssertionError("ebook visual review file is not a passing v1 review")
    if not review.get("reviewer") or not review.get("reviewed_at"):
        raise AssertionError("ebook visual review lacks reviewer or timestamp")
    if visual_summary.get("reviewer") != review.get("reviewer"):
        raise AssertionError("ebook visual reviewer differs from review evidence")
    if visual_summary.get("reviewed_at") != review.get("reviewed_at"):
        raise AssertionError("ebook visual review timestamp differs from review evidence")
    if review.get("pdf_sha256") != pdf_record["sha256"]:
        raise AssertionError("ebook visual review is not bound to the current PDF")
    if review.get("rendered_pages_sha256") != rendered_pages_sha:
        raise AssertionError("ebook visual review is not bound to current rendered pages")
    expected_contact_hashes = {
        record["path"]: record["sha256"] for _, record in checked_contacts
    }
    if review.get("contact_sheet_sha256") != expected_contact_hashes:
        raise AssertionError("ebook visual review is not bound to current contact sheets")

    # Exact link-field checks are deliberately cross-checked with the generated
    # HTML and PDF metadata, so a permissive HTML-only audit cannot pass.
    if html_links.get("external_link_count") != 12:
        raise AssertionError("ebook HTML audit must confirm 12 external links")
    html_urls = html_links.get("external_urls")
    pdf_urls = pdf_link_audit.get("external_urls")
    if not isinstance(html_urls, list) or len(html_urls) != 12 or len(set(html_urls)) != 12:
        raise AssertionError("ebook HTML audit external URL set is invalid")
    if pdf_link_audit.get("external_annotation_count") != 12:
        raise AssertionError("ebook PDF must contain 12 external link annotations")
    if pdf_link_audit.get("internal_annotation_count") != 70:
        raise AssertionError("ebook PDF must contain 70 TOC link annotations")
    if metadata_totals.get("internal_link_annotation_count") != 70:
        raise AssertionError("ebook PDF render metadata must confirm 70 TOC links")
    if metadata_totals.get("external_link_annotation_count") != 12:
        raise AssertionError("ebook PDF render metadata must confirm 12 external links")
    if not isinstance(pdf_urls, list) or sorted(pdf_urls) != sorted(html_urls):
        raise AssertionError("ebook PDF external URLs differ from generated HTML")
    if sorted(html_urls) != sorted(parser.external_links):
        raise AssertionError("ebook QA external URLs differ from current generated HTML")

    return (
        f"PDF {pages} pages; schema-v2 inputs/artifacts, 70 numbered TOC links, "
        "24 native MathML blocks, 7 figures, 12 external links, render QA, "
        "contact sheets, and visual review are bound"
    )


def count_newlines(path: Path) -> int:
    count = 0
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(16 * 1024 * 1024), b""):
            count += block.count(b"\n")
    return count


def check_full_local_data() -> str:
    archive = ROOT / "rtu_data_full.csv.zip"
    csv_path = ROOT / "rtu_data_full.csv"
    if not archive.is_file() or not csv_path.is_file():
        raise AssertionError("local ZIP and CSV are required for --full")
    expected_sha = (ROOT / "data/rtu_data_full.csv.zip.sha256").read_text(encoding="utf-8").split()[0]
    if sha256(archive) != expected_sha:
        raise AssertionError("local release ZIP SHA-256 mismatch")
    with zipfile.ZipFile(archive) as bundle:
        info = bundle.getinfo("rtu_data_full.csv")
        if info.file_size != csv_path.stat().st_size:
            raise AssertionError("CSV size differs from ZIP entry")
    with csv_path.open("r", encoding="utf-8", newline="") as stream:
        header = next(csv.reader(stream))
    if header != EXPECTED_COLUMNS:
        raise AssertionError(f"CSV schema mismatch: {header}")
    data_rows = count_newlines(csv_path) - 1
    if data_rows != 33_696_013:
        raise AssertionError(f"CSV row count {data_rows:,} != 33,696,013")
    raw_sha = sha256(csv_path)
    expected_raw_sha = (
        ROOT / "data/rtu_data_full.csv.sha256"
    ).read_text(encoding="utf-8").split()[0]
    if raw_sha != expected_raw_sha:
        raise AssertionError("local CSV SHA-256 mismatch")
    for metadata_path in (
        ROOT / "eda_outputs/eda_metadata.json",
        ROOT / "rtu_efficiency_outputs/scan_metadata.json",
    ):
        metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
        recorded_sha = metadata.get("provenance", {}).get("source", {}).get("sha256")
        if recorded_sha != raw_sha:
            raise AssertionError(f"raw CSV SHA-256 differs from {relative(metadata_path)}")
    return f"local ZIP hash, CSV size/schema/SHA-256, and {data_rows:,} rows agree"


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--full", action="store_true", help="also hash and scan the local 6.4 GiB dataset artifacts")
    parser.add_argument("--json-out", type=Path, help="write the result payload to this path")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    evaluation = Evaluation()
    files = project_files()
    tracked = tracked_files()

    evaluation.check("inventory", lambda: check_inventory(files))
    evaluation.check("required workflow files", check_required_files)
    evaluation.check("Codex goal configuration", check_goal_config)
    evaluation.check("raw-data-free CI workflow", check_ci_workflow)
    evaluation.check("JSON and Notebook syntax", lambda: check_json(files))
    evaluation.check("Notebook stored outputs", lambda: check_notebooks(files))
    evaluation.check("Python syntax", lambda: check_python(files))
    evaluation.check("shell syntax", lambda: check_shell(files))
    evaluation.check("unit and regression tests", check_tests)
    evaluation.check("Markdown local links", lambda: check_markdown_links(files))
    evaluation.check("credential signatures", lambda: check_secret_hygiene(files))
    evaluation.check("Git artifact hygiene", lambda: check_git_hygiene(tracked))
    evaluation.check("dataset contract", check_dataset_contract)
    evaluation.check("raw CSV schema contract", check_raw_schema_contract)
    evaluation.check("basic EDA semantics", check_basic_eda_semantics)
    evaluation.check("analysis provenance", check_analysis_provenance)
    evaluation.check("CSV output structure", lambda: check_csv_outputs(files))
    evaluation.check("efficiency scanner architecture", check_efficiency_scanner_architecture)
    evaluation.check(
        "efficiency analysis architecture",
        check_efficiency_analysis_architecture,
    )
    evaluation.check(
        "downstream analysis metadata integrity",
        lambda: check_efficiency_analysis_metadata(
            verify_ignored_local=args.full
        ),
    )
    evaluation.check(
        "SENS-001 sensitivity integrity",
        lambda: check_sensitivity_integrity(verify_ignored_local=args.full),
    )
    evaluation.check(
        "REPORT-001 local change-report contract",
        lambda: check_change_report_integrity(require_local_outputs=args.full),
    )
    evaluation.check("analysis unit semantics", check_analysis_semantics)
    evaluation.check("explanation unit contract", check_explanation_unit_contract)
    evaluation.check(
        "bounded anomaly cache",
        lambda: check_anomaly_cache_contract(require_private_file=args.full),
    )
    evaluation.check("pseudonymized local dashboard", check_dashboard)
    evaluation.check("ebook artifact integrity", check_ebook)
    if args.full:
        evaluation.check("full local dataset integrity", check_full_local_data)
    else:
        evaluation.warn("full local dataset integrity", "skipped; run with --full")

    counts = {status: sum(item.status == status for item in evaluation.results) for status in ["PASS", "WARN", "FAIL"]}
    for item in evaluation.results:
        print(f"[{item.status}] {item.name}: {item.detail}")
    print(f"SUMMARY pass={counts['PASS']} warn={counts['WARN']} fail={counts['FAIL']}")

    if args.json_out:
        output = args.json_out if args.json_out.is_absolute() else ROOT / args.json_out
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(
            json.dumps({"summary": counts, "results": [asdict(item) for item in evaluation.results]}, indent=2, ensure_ascii=False)
            + "\n",
            encoding="utf-8",
        )

    return 1 if evaluation.failed else 0


if __name__ == "__main__":
    sys.exit(main())
