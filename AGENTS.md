# Codex project instructions

This repository uses a persistent goal workflow.

## Start here

1. Read `GOAL.md` and `PROJECT_AUDIT.md` completely.
2. Run `git status --short --branch` and preserve unrelated changes.
3. Run `python3 scripts/evaluate_project.py` for a fast baseline.
4. Work on the highest-priority `READY` item in `PROJECT_AUDIT.md`. Do not skip a higher item without recording why it is blocked.

## Safety boundaries

- Treat `rtu_data_full.csv`, `rtu_data_full.csv.zip`, equipment names, and row-level outputs as private operational telemetry.
- Never add raw telemetry, the release ZIP, ignored row-level outputs, secrets, or credentials to Git.
- Do not change GitHub visibility, create/upload a Release, push, publish, or deploy without explicit user approval.
- Do not claim measured energy efficiency, faults, or standards violations without field-confirmed units, production/throughput data, meter specifications, and validation labels.
- Generated numbers must come from their canonical script or notebook, not manual edits.

## Sources of truth

- Persistent outcome and completion criteria: `GOAL.md`
- Priority, status, evidence, and score: `PROJECT_AUDIT.md`
- Dataset contract and checksum: `DATASET.md` and `data/rtu_data_full.csv.zip.sha256`
- Time-axis and duplicate-key policy: `DATASET.md`
- Basic EDA generator and fresh-clone Notebook bootstrap: `rtu_eda.py`
- Detailed-analysis typed scan/cache/CLI contract: `rtu_efficiency_scan.py`
- Detailed-analysis canonical full-pipeline CLI, scoring, validation, exclusive output lock, and atomic export: `rtu_efficiency_analysis.py`
- Label-free component-weight/decision-quantile stability analysis and direct-name-free, output-local pseudonymized atomic export: `rtu_sensitivity.py`
- Sensitivity provenance, aggregate results, and commit marker: `rtu_sensitivity_outputs/sensitivity_metadata.json` and `rtu_sensitivity_outputs/SENSITIVITY_REPORT.md`
- Local-only monthly relative-change screening from bound daily/monthly summaries: `rtu_change_report.py`
- Ignored local change-report commit marker and artifacts: `rtu_change_report_outputs/change_report_metadata.json` and `rtu_change_report_outputs/MONTHLY_CHANGE_REPORT.md`
- Cache fingerprint primitives: `rtu_cache.py`
- Exact raw CSV order/type preflight plus all-chunk wide-parse validation and consumer normalization contract: `rtu_schema.py`
- Shared analysis provenance contract: `rtu_provenance.py`
- Measurement-unit contract: `rtu_units.py`
- Detailed analysis interpretation and visualization: `RTU_Power_Efficiency_Analysis.ipynb`
- Downstream analysis provenance and 11-table hashes: `rtu_efficiency_outputs/analysis_metadata.json`
- Direct-name-free, output-local pseudonymized dashboard snapshot generator: `dashboard/scripts/sync-dashboard-data.mjs`
- Local read-only dashboard UI and snapshot: `dashboard/app/Dashboard.tsx` and `dashboard/app/data/dashboard-data.json`
- Ebook build: `ebook_archive/RTU_Energy_Analytics_A_to_Z/sources/build_ebook.py`
- Ebook release evidence: `ebook_archive/RTU_Energy_Analytics_A_to_Z/manifest.json` and `qa/render_audit.json`

The deterministic `EQ-##` aliases are not anonymous or linkage-safe: tracked
companion summaries contain raw equipment names and can permit re-linkage in the
repository context. Sensitivity and dashboard artifacts are local/private only
and are not approved for public release or deployment.

Keep the entire real `rtu_change_report_outputs/` directory local and ignored
until SEC-001 and the release/license scope are resolved. Its aliases remain
re-linkable, and its screening levels are not faults, efficiency measurements,
statistical significance, or standards findings.

## Verification

- Fast structural evaluation: `python3 scripts/evaluate_project.py`
- Full local data/artifact evaluation: `python3 scripts/evaluate_project.py --full`
- Dataset acquisition and ZIP checksum: `bash scripts/download_dataset.sh`
- Basic EDA regeneration: `python3 rtu_eda.py` (large-data run; updates report, Notebook, and outputs)
- Basic EDA regeneration without overwriting an executing Notebook: `python3 rtu_eda.py --skip-notebook`
- Detailed canonical scan/cache → analysis → validation → 11-table export: `python3 -m rtu_efficiency_analysis --data-path rtu_data_full.csv --output-dir rtu_efficiency_outputs`
- Detailed scanner/cache only: `python3 -m rtu_efficiency_scan --data-path rtu_data_full.csv --output-dir rtu_efficiency_outputs`
- Detailed forced rescan: append `--force-rescan` to either detailed command
- Sensitivity analysis from the canonical scored-window artifact: `python3 -m rtu_sensitivity`
- Sensitivity synthetic/privacy/atomicity regressions: `python3 -m unittest tests.test_rtu_sensitivity -v`
- Local monthly relative-change report: `python3 -m rtu_change_report`
- Change-report synthetic/privacy/atomicity regressions: `python3 -m unittest tests.test_rtu_change_report -v`
- Python syntax: `python3 -m compileall -q rtu_eda.py rtu_cache.py rtu_change_report.py rtu_efficiency.py rtu_efficiency_scan.py rtu_efficiency_analysis.py rtu_sensitivity.py rtu_provenance.py rtu_schema.py rtu_units.py scripts tests ebook_archive/RTU_Energy_Analytics_A_to_Z/sources ebook_archive/RTU_Energy_Analytics_A_to_Z/qa`
- Installed Python dependency consistency: `python3 -m pip check`
- Unit/regression tests: `python3 -m unittest discover -s tests -v`
- Raw schema drift tests: `python3 -m unittest tests.test_rtu_schema -v`
- Dashboard clean install: `cd dashboard && npm ci`
- Dashboard freshness/type/lint/build/regression checks: `cd dashboard && npm run check-data && npx tsc --noEmit && npm run lint && npm test`
- Dashboard dependency audit: `cd dashboard && npm audit --omit=dev && npm audit`
- Ebook build, full-page QA, and manifest: `cd ebook_archive/RTU_Energy_Analytics_A_to_Z && python3 sources/build_ebook.py`
- Ebook artifact/hash verification: `cd ebook_archive/RTU_Energy_Analytics_A_to_Z && python3 sources/build_ebook.py --verify`

After an ebook layout change, inspect every generated contact sheet before using
`--approve-visual-review`. A previous visual approval is not evidence for a new
PDF or raster fingerprint.

Use the full evaluation after changing dataset handling, cache semantics, analysis formulas, generated summaries, notebook outputs, ebook sources, or release metadata. Record the exact command and result in `PROJECT_AUDIT.md` after each completed item.
