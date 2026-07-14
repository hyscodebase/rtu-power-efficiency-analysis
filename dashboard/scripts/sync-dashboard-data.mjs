import { createHash, randomBytes } from "node:crypto";
import {
  closeSync,
  fsyncSync,
  lstatSync,
  mkdirSync,
  openSync,
  readFileSync,
  renameSync,
  unlinkSync,
  writeFileSync,
} from "node:fs";
import { basename, dirname, isAbsolute, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const SCRIPT_PATH = fileURLToPath(import.meta.url);
const DASHBOARD_ROOT = resolve(dirname(SCRIPT_PATH), "..");
const REPOSITORY_ROOT = resolve(DASHBOARD_ROOT, "..");

export const DEFAULT_METADATA_PATH = resolve(
  REPOSITORY_ROOT,
  "rtu_efficiency_outputs",
  "analysis_metadata.json",
);
export const DEFAULT_OUTPUT_PATH = resolve(
  DASHBOARD_ROOT,
  "app",
  "data",
  "dashboard-data.json",
);

const MAX_OUTPUT_BYTES = 8 * 1024 * 1024;
const ISO_DATE = /^\d{4}-\d{2}-\d{2}$/;
const ISO_MONTH = /^\d{4}-\d{2}$/;
const SHA256 = /^[a-f0-9]{64}$/;

export const SOURCE_SPECS = Object.freeze([
  Object.freeze({
    key: "equipment",
    basename: "module_diagnostic_summary.csv",
    maxRows: 99,
    maxBytes: 512 * 1024,
    requiredColumns: Object.freeze([
      "module(equipment)",
      "rows",
      "active_power_mean",
      "pf_vi_weighted_mean",
      "current_unbalance_mean",
      "line_voltage_unbalance_mean",
      "low_pf_exposure_pct",
      "low_voltage_exposure_pct",
      "diagnostic_exposure_pct",
    ]),
  }),
  Object.freeze({
    key: "daily",
    basename: "daily_equipment_metrics.csv",
    maxRows: 50_000,
    maxBytes: 4 * 1024 * 1024,
    requiredColumns: Object.freeze([
      "module(equipment)",
      "date",
      "active_power_mean",
      "pf_vi_weighted_pct",
      "low_pf_exposure_pct",
      "low_voltage_exposure_pct",
      "risk_mean",
      "relative_excess_active_power_time_native_hours",
    ]),
  }),
  Object.freeze({
    key: "monthly",
    basename: "monthly_anomaly_exposure.csv",
    maxRows: 5_000,
    maxBytes: 1024 * 1024,
    requiredColumns: Object.freeze([
      "module(equipment)",
      "month",
      "total_rows",
      "low_pf_exposure_pct",
      "low_voltage_exposure_pct",
    ]),
  }),
  Object.freeze({
    key: "topRisk",
    basename: "top_risk_windows.csv",
    maxRows: 1_000,
    maxBytes: 1024 * 1024,
    requiredColumns: Object.freeze([
      "module(equipment)",
      "window_start",
      "diagnostic_risk_score",
      "main_reason",
      "active_power_mean",
      "relative_excess_active_power_time_native_hours",
      "pf_vi_weighted_pct",
      "low_pf_exposure_pct",
      "low_voltage_exposure_pct",
      "current_unbalance_pct",
    ]),
  }),
  Object.freeze({
    key: "episodes",
    basename: "persistent_15min_episodes.csv",
    maxRows: 10_000,
    maxBytes: 4 * 1024 * 1024,
    requiredColumns: Object.freeze([
      "module(equipment)",
      "start",
      "end",
      "duration_minutes",
      "windows",
      "mean_risk",
      "max_risk",
      "relative_excess_active_power_time_native_hours",
      "mean_pf",
      "low_pf_exposure_pct",
      "low_voltage_exposure_pct",
    ]),
  }),
  Object.freeze({
    key: "earlyLate",
    basename: "early_vs_late_30day.csv",
    maxRows: 99,
    maxBytes: 512 * 1024,
    requiredColumns: Object.freeze([
      "module(equipment)",
      "active_power_change_pct",
      "pf_change_pp",
      "low_pf_exposure_change_pp",
      "low_voltage_exposure_change_pp",
    ]),
  }),
]);

function invariant(condition, message) {
  if (!condition) {
    throw new Error(message);
  }
}

function isObject(value) {
  return value !== null && typeof value === "object" && !Array.isArray(value);
}

function sha256(buffer) {
  return createHash("sha256").update(buffer).digest("hex");
}

function compareText(left, right) {
  if (left < right) return -1;
  if (left > right) return 1;
  return 0;
}

function finishCsvRow(rows, row, field) {
  row.push(field);
  rows.push(row);
}

/**
 * Parse an RFC 4180-style CSV document, including escaped quotes and quoted
 * commas/newlines. The parser is deliberately dependency-free so the data
 * snapshot can be refreshed before dashboard dependencies are installed.
 */
export function parseCsvDocument(text, sourceName = "CSV") {
  invariant(typeof text === "string", `${sourceName}: CSV input must be text`);
  invariant(!text.includes("\0"), `${sourceName}: NUL byte is not allowed`);

  const rows = [];
  let row = [];
  let field = "";
  let inQuotes = false;
  let quoteClosed = false;

  for (let index = 0; index < text.length; index += 1) {
    const character = text[index];

    if (inQuotes) {
      if (character === '"') {
        if (text[index + 1] === '"') {
          field += '"';
          index += 1;
        } else {
          inQuotes = false;
          quoteClosed = true;
        }
      } else {
        field += character;
      }
      continue;
    }

    if (quoteClosed) {
      if (character === ",") {
        row.push(field);
        field = "";
        quoteClosed = false;
      } else if (character === "\n" || character === "\r") {
        finishCsvRow(rows, row, field);
        row = [];
        field = "";
        quoteClosed = false;
        if (character === "\r" && text[index + 1] === "\n") index += 1;
      } else {
        throw new Error(`${sourceName}: unexpected character after quote`);
      }
      continue;
    }

    if (character === '"') {
      invariant(field.length === 0, `${sourceName}: quote inside unquoted field`);
      inQuotes = true;
    } else if (character === ",") {
      row.push(field);
      field = "";
    } else if (character === "\n" || character === "\r") {
      finishCsvRow(rows, row, field);
      row = [];
      field = "";
      if (character === "\r" && text[index + 1] === "\n") index += 1;
    } else {
      field += character;
    }
  }

  invariant(!inQuotes, `${sourceName}: unterminated quoted field`);
  if (quoteClosed || row.length > 0 || field.length > 0) {
    finishCsvRow(rows, row, field);
  }
  invariant(rows.length > 0, `${sourceName}: CSV is empty`);

  const headers = rows[0].map((header, index) =>
    index === 0 ? header.replace(/^\uFEFF/, "") : header,
  );
  invariant(headers.length > 0, `${sourceName}: header is empty`);
  invariant(headers.every((header) => header.length > 0), `${sourceName}: blank header`);
  invariant(new Set(headers).size === headers.length, `${sourceName}: duplicate header`);

  const records = rows.slice(1).map((values, rowIndex) => {
    invariant(
      values.length === headers.length,
      `${sourceName}: row ${rowIndex + 2} has ${values.length} fields; expected ${headers.length}`,
    );
    const record = Object.create(null);
    headers.forEach((header, columnIndex) => {
      record[header] = values[columnIndex];
    });
    return record;
  });

  return { headers, records };
}

export function parseCsv(text, sourceName = "CSV") {
  return parseCsvDocument(text, sourceName).records;
}

function validateAnalysisMetadata(metadata) {
  invariant(isObject(metadata), "analysis metadata must be an object");
  invariant(
    typeof metadata.generated_at_utc === "string" &&
      Number.isFinite(Date.parse(metadata.generated_at_utc)),
    "analysis metadata has invalid generated_at_utc",
  );
  invariant(
    typeof metadata.analysis_code_version === "string" &&
      metadata.analysis_code_version.length > 0,
    "analysis metadata has invalid analysis_code_version",
  );
  invariant(
    typeof metadata.scan_cache_fingerprint === "string" &&
      SHA256.test(metadata.scan_cache_fingerprint),
    "analysis metadata has invalid scan fingerprint",
  );
  invariant(isObject(metadata.artifacts), "analysis metadata has no artifact map");

  const units = metadata.unit_config;
  invariant(isObject(units), "analysis metadata has no unit contract");
  invariant(
    units.units_confirmed === false &&
      units.active_power_unit === "native" &&
      units.accumulated_energy_unit === "native" &&
      units.active_power_to_watts === null &&
      units.accumulated_energy_to_wh === null,
    "dashboard requires the unconfirmed/native unit contract",
  );
}

function validateArtifactRecord(record, spec) {
  invariant(isObject(record), `${spec.basename}: metadata record is missing`);
  invariant(record.path === spec.basename, `${spec.basename}: unsafe metadata path`);
  invariant(
    Number.isSafeInteger(record.rows) && record.rows >= 0 && record.rows <= spec.maxRows,
    `${spec.basename}: metadata row count exceeds the bounded contract`,
  );
  invariant(
    Number.isSafeInteger(record.bytes) &&
      record.bytes >= 0 &&
      record.bytes <= spec.maxBytes,
    `${spec.basename}: metadata byte count exceeds the bounded contract`,
  );
  invariant(
    typeof record.sha256 === "string" && SHA256.test(record.sha256),
    `${spec.basename}: metadata SHA-256 is invalid`,
  );
}

/**
 * Verify every selected artifact against analysis_metadata.json before any CSV
 * is parsed. Buffers are retained only after byte and SHA-256 checks pass.
 */
export function verifySourceArtifacts({
  metadataPath = DEFAULT_METADATA_PATH,
  outputsDir = dirname(metadataPath),
} = {}) {
  const metadataBuffer = readFileSync(metadataPath);
  const metadata = JSON.parse(new TextDecoder("utf-8", { fatal: true }).decode(metadataBuffer));
  validateAnalysisMetadata(metadata);

  const resolvedOutputsDir = resolve(outputsDir);
  const sources = SOURCE_SPECS.map((spec) => {
    const record = metadata.artifacts[spec.basename];
    validateArtifactRecord(record, spec);

    const sourcePath = resolve(resolvedOutputsDir, spec.basename);
    invariant(dirname(sourcePath) === resolvedOutputsDir, `${spec.basename}: unsafe source path`);
    const fileStat = lstatSync(sourcePath);
    invariant(fileStat.isFile() && !fileStat.isSymbolicLink(), `${spec.basename}: not a regular file`);
    invariant(fileStat.size === record.bytes, `${spec.basename}: byte count mismatch`);

    const buffer = readFileSync(sourcePath);
    invariant(buffer.byteLength === record.bytes, `${spec.basename}: byte count changed while reading`);
    invariant(sha256(buffer) === record.sha256, `${spec.basename}: SHA-256 mismatch`);

    return {
      spec,
      buffer,
      artifact: Object.freeze({
        basename: spec.basename,
        rows: record.rows,
        bytes: record.bytes,
        sha256: record.sha256,
      }),
    };
  });

  const metadataAfterVerification = readFileSync(metadataPath);
  invariant(
    metadataBuffer.equals(metadataAfterVerification),
    "analysis metadata changed while verifying dashboard sources",
  );

  return { metadata, sources };
}

function parseVerifiedSources(verified) {
  const decoder = new TextDecoder("utf-8", { fatal: true });
  return new Map(
    verified.sources.map(({ spec, buffer, artifact }) => {
      const document = parseCsvDocument(decoder.decode(buffer), spec.basename);
      const headers = new Set(document.headers);
      for (const column of spec.requiredColumns) {
        invariant(headers.has(column), `${spec.basename}: required column is missing`);
      }
      invariant(
        document.records.length === artifact.rows,
        `${spec.basename}: parsed row count does not match metadata`,
      );
      invariant(
        document.records.length <= spec.maxRows,
        `${spec.basename}: parsed rows exceed the bounded contract`,
      );
      return [spec.key, document.records];
    }),
  );
}

function requiredText(record, column, sourceName, rowNumber) {
  const value = record[column];
  invariant(
    typeof value === "string" && value.trim().length > 0,
    `${sourceName}: row ${rowNumber} has an empty ${column}`,
  );
  return value.trim();
}

function finiteNumber(record, column, sourceName, rowNumber) {
  const text = requiredText(record, column, sourceName, rowNumber);
  const value = Number(text);
  invariant(Number.isFinite(value), `${sourceName}: row ${rowNumber} has invalid ${column}`);
  return Object.is(value, -0) ? 0 : value;
}

function nonNegativeInteger(record, column, sourceName, rowNumber) {
  const value = finiteNumber(record, column, sourceName, rowNumber);
  invariant(
    Number.isSafeInteger(value) && value >= 0,
    `${sourceName}: row ${rowNumber} has non-integer ${column}`,
  );
  return value;
}

function dateText(record, column, sourceName, rowNumber) {
  const value = requiredText(record, column, sourceName, rowNumber);
  invariant(ISO_DATE.test(value), `${sourceName}: row ${rowNumber} has invalid ${column}`);
  invariant(
    new Date(`${value}T00:00:00Z`).toISOString().startsWith(value),
    `${sourceName}: row ${rowNumber} has invalid calendar date`,
  );
  return value;
}

function monthText(record, column, sourceName, rowNumber) {
  const value = requiredText(record, column, sourceName, rowNumber);
  invariant(ISO_MONTH.test(value), `${sourceName}: row ${rowNumber} has invalid ${column}`);
  const month = Number(value.slice(5));
  invariant(month >= 1 && month <= 12, `${sourceName}: row ${rowNumber} has invalid month`);
  return value;
}

function timestampText(record, column, sourceName, rowNumber) {
  const value = requiredText(record, column, sourceName, rowNumber);
  invariant(Number.isFinite(Date.parse(value)), `${sourceName}: row ${rowNumber} has invalid ${column}`);
  return value;
}

function assertUnique(records, key, label) {
  const keys = records.map(key);
  invariant(new Set(keys).size === keys.length, `${label}: duplicate output key`);
}

function assertEquipmentCoverage(records, equipmentIds, label) {
  const present = new Set(records.map((record) => record.equipmentId));
  invariant(
    equipmentIds.every((equipmentId) => present.has(equipmentId)),
    `${label}: one or more equipment aliases are missing`,
  );
}

function aliasFor(record, aliases, sourceName, rowNumber) {
  const rawName = requiredText(record, "module(equipment)", sourceName, rowNumber);
  const alias = aliases.get(rawName);
  invariant(alias !== undefined, `${sourceName}: row ${rowNumber} references unknown equipment`);
  return alias;
}

function containsAbsolutePath(value) {
  return (
    isAbsolute(value) ||
    /^[A-Za-z]:[\\/]/.test(value) ||
    /^\\\\/.test(value) ||
    /(?:^|[\s("'=])\/(?:Users|home|private|tmp|var|etc)\//.test(value)
  );
}

/** Guard direct raw-name/path omission only; this does not establish anonymity or linkage safety. */
export function assertDashboardPrivacy(payload, rawEquipmentNames) {
  const visit = (value) => {
    if (typeof value === "string") {
      invariant(!containsAbsolutePath(value), "dashboard snapshot contains an absolute path");
      for (const rawName of rawEquipmentNames) {
        invariant(!value.includes(rawName), "dashboard snapshot contains a raw equipment name");
      }
    } else if (Array.isArray(value)) {
      value.forEach(visit);
    } else if (isObject(value)) {
      Object.values(value).forEach(visit);
    }
  };
  visit(payload);
}

/**
 * Build a bounded payload with output-local equipment pseudonyms.
 * Companion repository summaries can relink EQ aliases, so this is not anonymization.
 */
export function buildDashboardData(metadata, sourceRows, sourceArtifacts) {
  const equipmentSource = sourceRows.get("equipment");
  invariant(Array.isArray(equipmentSource) && equipmentSource.length > 0, "equipment source is empty");

  const equipmentByRawName = new Map();
  equipmentSource.forEach((record, index) => {
    const rawName = requiredText(
      record,
      "module(equipment)",
      "module_diagnostic_summary.csv",
      index + 2,
    );
    invariant(!equipmentByRawName.has(rawName), "equipment source contains a duplicate name");
    equipmentByRawName.set(rawName, record);
  });

  const rawEquipmentNames = [...equipmentByRawName.keys()].sort(compareText);
  invariant(rawEquipmentNames.length <= 99, "equipment count exceeds EQ-01 alias contract");
  const aliases = new Map(
    rawEquipmentNames.map((rawName, index) => [
      rawName,
      `EQ-${String(index + 1).padStart(2, "0")}`,
    ]),
  );

  const equipment = rawEquipmentNames.map((rawName) => {
    const record = equipmentByRawName.get(rawName);
    return {
      id: aliases.get(rawName),
      rows: nonNegativeInteger(record, "rows", "module_diagnostic_summary.csv", 0),
      activePowerMean: finiteNumber(record, "active_power_mean", "module_diagnostic_summary.csv", 0),
      pfPct: finiteNumber(record, "pf_vi_weighted_mean", "module_diagnostic_summary.csv", 0),
      currentUnbalancePct: finiteNumber(
        record,
        "current_unbalance_mean",
        "module_diagnostic_summary.csv",
        0,
      ),
      voltageUnbalancePct: finiteNumber(
        record,
        "line_voltage_unbalance_mean",
        "module_diagnostic_summary.csv",
        0,
      ),
      lowPfPct: finiteNumber(record, "low_pf_exposure_pct", "module_diagnostic_summary.csv", 0),
      lowVoltagePct: finiteNumber(
        record,
        "low_voltage_exposure_pct",
        "module_diagnostic_summary.csv",
        0,
      ),
      diagnosticExposurePct: finiteNumber(
        record,
        "diagnostic_exposure_pct",
        "module_diagnostic_summary.csv",
        0,
      ),
    };
  });

  const daily = sourceRows.get("daily").map((record, index) => ({
    equipmentId: aliasFor(record, aliases, "daily_equipment_metrics.csv", index + 2),
    date: dateText(record, "date", "daily_equipment_metrics.csv", index + 2),
    activePowerMean: finiteNumber(
      record,
      "active_power_mean",
      "daily_equipment_metrics.csv",
      index + 2,
    ),
    pfPct: finiteNumber(record, "pf_vi_weighted_pct", "daily_equipment_metrics.csv", index + 2),
    lowPfPct: finiteNumber(
      record,
      "low_pf_exposure_pct",
      "daily_equipment_metrics.csv",
      index + 2,
    ),
    lowVoltagePct: finiteNumber(
      record,
      "low_voltage_exposure_pct",
      "daily_equipment_metrics.csv",
      index + 2,
    ),
    riskMean: finiteNumber(record, "risk_mean", "daily_equipment_metrics.csv", index + 2),
    relativeExcessNativeHours: finiteNumber(
      record,
      "relative_excess_active_power_time_native_hours",
      "daily_equipment_metrics.csv",
      index + 2,
    ),
  }));
  daily.sort(
    (left, right) =>
      compareText(left.equipmentId, right.equipmentId) || compareText(left.date, right.date),
  );

  const monthly = sourceRows.get("monthly").map((record, index) => ({
    equipmentId: aliasFor(record, aliases, "monthly_anomaly_exposure.csv", index + 2),
    month: monthText(record, "month", "monthly_anomaly_exposure.csv", index + 2),
    totalRows: nonNegativeInteger(
      record,
      "total_rows",
      "monthly_anomaly_exposure.csv",
      index + 2,
    ),
    lowPfPct: finiteNumber(
      record,
      "low_pf_exposure_pct",
      "monthly_anomaly_exposure.csv",
      index + 2,
    ),
    lowVoltagePct: finiteNumber(
      record,
      "low_voltage_exposure_pct",
      "monthly_anomaly_exposure.csv",
      index + 2,
    ),
  }));
  monthly.sort(
    (left, right) =>
      compareText(left.equipmentId, right.equipmentId) || compareText(left.month, right.month),
  );

  const topRisk = sourceRows.get("topRisk").map((record, index) => ({
    equipmentId: aliasFor(record, aliases, "top_risk_windows.csv", index + 2),
    windowStart: timestampText(record, "window_start", "top_risk_windows.csv", index + 2),
    riskScore: finiteNumber(record, "diagnostic_risk_score", "top_risk_windows.csv", index + 2),
    mainReason: requiredText(record, "main_reason", "top_risk_windows.csv", index + 2),
    activePowerMean: finiteNumber(record, "active_power_mean", "top_risk_windows.csv", index + 2),
    relativeExcessNativeHours: finiteNumber(
      record,
      "relative_excess_active_power_time_native_hours",
      "top_risk_windows.csv",
      index + 2,
    ),
    pfPct: finiteNumber(record, "pf_vi_weighted_pct", "top_risk_windows.csv", index + 2),
    lowPfPct: finiteNumber(record, "low_pf_exposure_pct", "top_risk_windows.csv", index + 2),
    lowVoltagePct: finiteNumber(
      record,
      "low_voltage_exposure_pct",
      "top_risk_windows.csv",
      index + 2,
    ),
    currentUnbalancePct: finiteNumber(
      record,
      "current_unbalance_pct",
      "top_risk_windows.csv",
      index + 2,
    ),
  }));
  topRisk.sort(
    (left, right) =>
      right.riskScore - left.riskScore ||
      compareText(left.equipmentId, right.equipmentId) ||
      compareText(left.windowStart, right.windowStart),
  );

  const episodes = sourceRows.get("episodes").map((record, index) => ({
    equipmentId: aliasFor(record, aliases, "persistent_15min_episodes.csv", index + 2),
    start: timestampText(record, "start", "persistent_15min_episodes.csv", index + 2),
    end: timestampText(record, "end", "persistent_15min_episodes.csv", index + 2),
    durationMinutes: finiteNumber(
      record,
      "duration_minutes",
      "persistent_15min_episodes.csv",
      index + 2,
    ),
    windows: nonNegativeInteger(record, "windows", "persistent_15min_episodes.csv", index + 2),
    meanRisk: finiteNumber(record, "mean_risk", "persistent_15min_episodes.csv", index + 2),
    maxRisk: finiteNumber(record, "max_risk", "persistent_15min_episodes.csv", index + 2),
    relativeExcessNativeHours: finiteNumber(
      record,
      "relative_excess_active_power_time_native_hours",
      "persistent_15min_episodes.csv",
      index + 2,
    ),
    meanPf: finiteNumber(record, "mean_pf", "persistent_15min_episodes.csv", index + 2),
    lowPfPct: finiteNumber(
      record,
      "low_pf_exposure_pct",
      "persistent_15min_episodes.csv",
      index + 2,
    ),
    lowVoltagePct: finiteNumber(
      record,
      "low_voltage_exposure_pct",
      "persistent_15min_episodes.csv",
      index + 2,
    ),
  }));
  episodes.sort(
    (left, right) =>
      compareText(left.equipmentId, right.equipmentId) ||
      compareText(left.start, right.start) ||
      compareText(left.end, right.end),
  );

  const earlyLate = sourceRows.get("earlyLate").map((record, index) => ({
    equipmentId: aliasFor(record, aliases, "early_vs_late_30day.csv", index + 2),
    activePowerChangePct: finiteNumber(
      record,
      "active_power_change_pct",
      "early_vs_late_30day.csv",
      index + 2,
    ),
    pfChangePp: finiteNumber(record, "pf_change_pp", "early_vs_late_30day.csv", index + 2),
    lowPfChangePp: finiteNumber(
      record,
      "low_pf_exposure_change_pp",
      "early_vs_late_30day.csv",
      index + 2,
    ),
    lowVoltageChangePp: finiteNumber(
      record,
      "low_voltage_exposure_change_pp",
      "early_vs_late_30day.csv",
      index + 2,
    ),
  }));
  earlyLate.sort((left, right) => compareText(left.equipmentId, right.equipmentId));

  const equipmentIds = equipment.map((record) => record.id);
  assertUnique(daily, (record) => `${record.equipmentId}\0${record.date}`, "daily");
  assertUnique(monthly, (record) => `${record.equipmentId}\0${record.month}`, "monthly");
  assertUnique(
    topRisk,
    (record) => `${record.equipmentId}\0${record.windowStart}`,
    "topRisk",
  );
  assertUnique(
    episodes,
    (record) => `${record.equipmentId}\0${record.start}\0${record.end}`,
    "episodes",
  );
  assertUnique(earlyLate, (record) => record.equipmentId, "earlyLate");
  assertEquipmentCoverage(daily, equipmentIds, "daily");
  assertEquipmentCoverage(monthly, equipmentIds, "monthly");
  assertEquipmentCoverage(earlyLate, equipmentIds, "earlyLate");

  const dates = daily.map((record) => record.date).sort(compareText);
  invariant(dates.length > 0, "daily source has no dates");

  const payload = {
    meta: {
      generatedAtUtc: metadata.generated_at_utc,
      analysisCodeVersion: metadata.analysis_code_version,
      scanFingerprint: metadata.scan_cache_fingerprint,
      unitMode: "unconfirmed/native",
      equipmentCount: equipment.length,
      dateStart: dates[0],
      dateEnd: dates[dates.length - 1],
      sourceArtifacts,
    },
    equipment,
    daily,
    monthly,
    topRisk,
    episodes,
    earlyLate,
  };

  assertDashboardPrivacy(payload, rawEquipmentNames);
  return payload;
}

function serializeDashboardData(payload) {
  const serialized = `${JSON.stringify(payload, null, 2)}\n`;
  const buffer = Buffer.from(serialized, "utf8");
  const outputBytes = buffer.byteLength;
  invariant(outputBytes <= MAX_OUTPUT_BYTES, "dashboard snapshot exceeds the 8 MiB bound");

  return {
    buffer,
    outputBytes,
    outputSha256: sha256(buffer),
  };
}

function atomicWriteJson(payload, outputPath) {
  const serialized = serializeDashboardData(payload);

  const outputDirectory = dirname(outputPath);
  mkdirSync(outputDirectory, { recursive: true });
  const temporaryPath = resolve(
    outputDirectory,
    `.${basename(outputPath)}.${process.pid}.${randomBytes(8).toString("hex")}.tmp`,
  );
  let descriptor;
  try {
    descriptor = openSync(temporaryPath, "wx", 0o644);
    writeFileSync(descriptor, serialized.buffer);
    fsyncSync(descriptor);
    closeSync(descriptor);
    descriptor = undefined;
    renameSync(temporaryPath, outputPath);
  } catch (error) {
    if (descriptor !== undefined) closeSync(descriptor);
    try {
      unlinkSync(temporaryPath);
    } catch (unlinkError) {
      if (unlinkError?.code !== "ENOENT") throw unlinkError;
    }
    throw error;
  }

  return {
    outputBytes: serialized.outputBytes,
    outputSha256: serialized.outputSha256,
  };
}

function prepareDashboardData({ metadataPath, outputsDir }) {
  const verified = verifySourceArtifacts({ metadataPath, outputsDir });
  const sourceRows = parseVerifiedSources(verified);
  const sourceArtifacts = verified.sources.map(({ artifact }) => artifact);
  const payload = buildDashboardData(verified.metadata, sourceRows, sourceArtifacts);
  return { payload, sourceArtifacts };
}

function summarizeDashboardData(payload, sourceArtifacts, output) {
  return {
    ...output,
    equipmentCount: payload.equipment.length,
    counts: {
      equipment: payload.equipment.length,
      daily: payload.daily.length,
      monthly: payload.monthly.length,
      topRisk: payload.topRisk.length,
      episodes: payload.episodes.length,
      earlyLate: payload.earlyLate.length,
    },
    dateStart: payload.meta.dateStart,
    dateEnd: payload.meta.dateEnd,
    sourceArtifacts,
  };
}

export function syncDashboardData({
  metadataPath = DEFAULT_METADATA_PATH,
  outputsDir = dirname(metadataPath),
  outputPath = DEFAULT_OUTPUT_PATH,
} = {}) {
  const { payload, sourceArtifacts } = prepareDashboardData({ metadataPath, outputsDir });
  const output = atomicWriteJson(payload, outputPath);
  return summarizeDashboardData(payload, sourceArtifacts, output);
}

/** Verify that the checked-in snapshot is current without modifying it. */
export function checkDashboardData({
  metadataPath = DEFAULT_METADATA_PATH,
  outputsDir = dirname(metadataPath),
  outputPath = DEFAULT_OUTPUT_PATH,
} = {}) {
  const { payload, sourceArtifacts } = prepareDashboardData({ metadataPath, outputsDir });
  const expected = serializeDashboardData(payload);
  const outputStat = lstatSync(outputPath);
  invariant(outputStat.isFile() && !outputStat.isSymbolicLink(), "dashboard snapshot is not a regular file");
  const actual = readFileSync(outputPath);
  invariant(
    actual.equals(expected.buffer),
    "dashboard snapshot is stale or differs from the verified canonical sources; run npm run sync-data",
  );
  return summarizeDashboardData(payload, sourceArtifacts, {
    outputBytes: expected.outputBytes,
    outputSha256: expected.outputSha256,
  });
}

function safeErrorMessage(error) {
  const message = error instanceof Error ? error.message : String(error);
  return message
    .replaceAll(REPOSITORY_ROOT, "<repository>")
    .replaceAll(DASHBOARD_ROOT, "<dashboard>");
}

if (process.argv[1] && resolve(process.argv[1]) === SCRIPT_PATH) {
  const arguments_ = process.argv.slice(2);
  try {
    invariant(
      arguments_.length === 0 || (arguments_.length === 1 && arguments_[0] === "--check"),
      "usage: node scripts/sync-dashboard-data.mjs [--check]",
    );
    const result = arguments_[0] === "--check" ? checkDashboardData() : syncDashboardData();
    console.log(JSON.stringify(result, null, 2));
  } catch (error) {
    console.error(`dashboard-data failed: ${safeErrorMessage(error)}`);
    process.exitCode = 1;
  }
}
