# RTU Data EDA Report

## Dataset

- Source file: `rtu_data_full.csv`
- File size: 4.57 GB
- Rows: 33,696,013
- Columns: 19
- Time range from `timestamp`: 2024-12-01 08:00:00 to 2025-04-30 07:00:00
- Time range from `localtime`: 2024-12-01 00:00:00 to 2025-04-30 00:00:00
- Unique modules: 13
- Sampling used for distribution/correlation plots: 170,000 rows

## Key Findings

- The data is a high-frequency RTU power-meter dataset with mostly 5-second intervals; the most common adjacent interval is shown below.
- `timestamp` is offset from `localtime` by either +8 hours or +7 hours, so calendar-based EDA outputs use `localtime`.
- Missing values were not observed in the scanned file for core columns, but quality checks found edge cases worth validating.
- `operation` is highly imbalanced if only one state dominates; use the operation distribution before training or anomaly modeling.
- `activePower` ranges from 864.44 to 5,220.93, with sample median 3,010.15 and sample p99 4,597.46.
- `reactivePowerLagging` ranges from 89.44 to 1,550.63.
- Phase current max across R/S/T is 30.00; power factor range across R/S/T is 60.00 to 100.00.
- `accumActiveEnergy` should be treated as a cumulative meter value and checked per module before using deltas.

## Operation Distribution

- `1`: 33,696,013 rows (100.00%)

## Most Common Adjacent Timestamp Intervals

Computed per module in file order.

- `5,000 ms`: 33,695,987
- `-3,595,000 ms`: 13

## Timestamp vs Localtime Offset

Computed as `timestamp` converted from epoch milliseconds minus parsed `localtime`.

- `8 hours` (`28,800` seconds): 22,042,800 rows (65.42%)
- `7 hours` (`25,200` seconds): 11,653,213 rows (34.58%)

## Timestamp Rollback Rows

| module(equipment) | prev_localtime_dt   | curr_localtime_dt   | prev_timestamp_dt   | curr_timestamp_dt   | diff_ms    |
| ----------------- | ------------------- | ------------------- | ------------------- | ------------------- | ---------- |
| 1(PM-3)           | 2025-03-09 02:59:55 | 2025-03-09 03:00:00 | 2025-03-09 10:59:55 | 2025-03-09 10:00:00 | -3,595,000 |
| 2(L-1전등)          | 2025-03-09 02:59:55 | 2025-03-09 03:00:00 | 2025-03-09 10:59:55 | 2025-03-09 10:00:00 | -3,595,000 |
| 3(분쇄기(2))         | 2025-03-09 02:59:55 | 2025-03-09 03:00:00 | 2025-03-09 10:59:55 | 2025-03-09 10:00:00 | -3,595,000 |
| 4(분쇄기(1))         | 2025-03-09 02:59:55 | 2025-03-09 03:00:00 | 2025-03-09 10:59:55 | 2025-03-09 10:00:00 | -3,595,000 |
| 5(좌측분전반)          | 2025-03-09 02:59:55 | 2025-03-09 03:00:00 | 2025-03-09 10:59:55 | 2025-03-09 10:00:00 | -3,595,000 |
| 11(우측분전반1)        | 2025-03-09 02:59:55 | 2025-03-09 03:00:00 | 2025-03-09 10:59:55 | 2025-03-09 10:00:00 | -3,595,000 |
| 12(4호기)           | 2025-03-09 02:59:55 | 2025-03-09 03:00:00 | 2025-03-09 10:59:55 | 2025-03-09 10:00:00 | -3,595,000 |
| 13(3호기)           | 2025-03-09 02:59:55 | 2025-03-09 03:00:00 | 2025-03-09 10:59:55 | 2025-03-09 10:00:00 | -3,595,000 |
| 14(2호기)           | 2025-03-09 02:59:55 | 2025-03-09 03:00:00 | 2025-03-09 10:59:55 | 2025-03-09 10:00:00 | -3,595,000 |
| 15(예비건조기)         | 2025-03-09 02:59:55 | 2025-03-09 03:00:00 | 2025-03-09 10:59:55 | 2025-03-09 10:00:00 | -3,595,000 |
| 16(호이스트)          | 2025-03-09 02:59:55 | 2025-03-09 03:00:00 | 2025-03-09 10:59:55 | 2025-03-09 10:00:00 | -3,595,000 |
| 17(6호기)           | 2025-03-09 02:59:55 | 2025-03-09 03:00:00 | 2025-03-09 10:59:55 | 2025-03-09 10:00:00 | -3,595,000 |
| 18(우측분전반2)        | 2025-03-09 02:59:55 | 2025-03-09 03:00:00 | 2025-03-09 10:59:55 | 2025-03-09 10:00:00 | -3,595,000 |

## Top Modules by Row Count

| module(equipment) | rows      | activePower_mean | activePower_max |
| ----------------- | --------- | ---------------- | --------------- |
| 1(PM-3)           | 2,592,001 | 3,010.41         | 5,184.14        |
| 2(L-1전등)          | 2,592,001 | 3,009.91         | 5,188.85        |
| 3(분쇄기(2))         | 2,592,001 | 3,009.57         | 5,171.16        |
| 4(분쇄기(1))         | 2,592,001 | 3,010.73         | 5,207.16        |
| 5(좌측분전반)          | 2,592,001 | 3,010.26         | 5,175.69        |
| 11(우측분전반1)        | 2,592,001 | 3,009.91         | 5,220.93        |
| 12(4호기)           | 2,592,001 | 3,010.03         | 5,209.82        |
| 13(3호기)           | 2,592,001 | 3,008.68         | 5,219.73        |
| 14(2호기)           | 2,592,001 | 3,009.70         | 5,193.97        |
| 15(예비건조기)         | 2,592,001 | 3,010.41         | 5,213.06        |

## Missing Data Summary

| column               | missing | missing_pct |
| -------------------- | ------- | ----------- |
| accumActiveEnergy    | 0       | 0.0000      |
| activePower          | 0       | 0.0000      |
| currentR             | 0       | 0.0000      |
| currentS             | 0       | 0.0000      |
| currentT             | 0       | 0.0000      |
| localtime            | 0       | 0.0000      |
| module(equipment)    | 0       | 0.0000      |
| operation            | 0       | 0.0000      |
| powerFactorR         | 0       | 0.0000      |
| powerFactorS         | 0       | 0.0000      |
| powerFactorT         | 0       | 0.0000      |
| reactivePowerLagging | 0       | 0.0000      |
| timestamp            | 0       | 0.0000      |
| voltageR             | 0       | 0.0000      |
| voltageRS            | 0       | 0.0000      |
| voltageS             | 0       | 0.0000      |
| voltageST            | 0       | 0.0000      |
| voltageT             | 0       | 0.0000      |
| voltageTR            | 0       | 0.0000      |

## Data Quality Flags

- Non-positive phase-voltage rows: 0
- Negative current rows: 0
- Negative active power rows: 0
- Power factor outside 0-100 rows: 0
- Non-monotonic `accumActiveEnergy` adjacent steps in file order: 0
- Non-positive adjacent timestamp steps in file order: 13
- Adjacent duplicate `(module, timestamp)` steps in file order: 0

## Generated Files

- `eda_outputs/module_row_counts.png`
- `eda_outputs/active_power_distribution.png`
- `eda_outputs/daily_active_power_mean.png`
- `eda_outputs/hourly_active_power_by_module.png`
- `eda_outputs/correlation_heatmap.png`
- `eda_outputs/selected_metric_boxplot.png`

Detailed CSV summaries are in `eda_outputs/`.
