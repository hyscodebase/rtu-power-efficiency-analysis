import assert from "node:assert/strict";
import { access, mkdtemp, readFile, readdir, rm, writeFile } from "node:fs/promises";
import { createHash } from "node:crypto";
import { tmpdir } from "node:os";
import { join } from "node:path";
import test from "node:test";

import {
  DEFAULT_OUTPUT_PATH,
  SOURCE_SPECS,
  checkDashboardData,
  parseCsvDocument,
  syncDashboardData,
} from "../scripts/sync-dashboard-data.mjs";

function sha256(buffer) {
  return createHash("sha256").update(buffer).digest("hex");
}

async function render() {
  const workerUrl = new URL("../dist/server/index.js", import.meta.url);
  workerUrl.searchParams.set("test", `${process.pid}-${Date.now()}`);
  const { default: worker } = await import(workerUrl.href);

  return worker.fetch(
    new Request("http://localhost/", {
      headers: { accept: "text/html" },
    }),
    {
      ASSETS: {
        fetch: async () => new Response("Not found", { status: 404 }),
      },
      IMAGES: {
        input() {
          throw new Error("image optimization is not used by this dashboard");
        },
      },
    },
    {
      waitUntil() {},
      passThroughOnException() {},
    },
  );
}

test("RFC 4180 parser preserves quoted commas, newlines, and doubled quotes", () => {
  const document = parseCsvDocument(
    'id,note\r\n1,"alpha,beta"\r\n2,"line one\r\nline ""two"""\r\n',
    "fixture.csv",
  );

  assert.deepEqual(document.headers, ["id", "note"]);
  assert.equal(document.records.length, 2);
  assert.equal(document.records[0].note, "alpha,beta");
  assert.equal(document.records[1].note, 'line one\r\nline "two"');
  assert.throws(
    () => parseCsvDocument('id,note\n1,"unterminated\n', "bad.csv"),
    /unterminated quoted field/,
  );
});

test("snapshot is bounded, deterministic, provenance-bound, and omits direct identifiers", async () => {
  const temporaryDirectory = await mkdtemp(join(tmpdir(), "last-dashboard-check-"));
  const temporaryOutput = join(temporaryDirectory, "dashboard-data.json");
  try {
    const generated = syncDashboardData({ outputPath: temporaryOutput });
    const checked = checkDashboardData({ outputPath: temporaryOutput });
    assert.deepEqual(checked, generated);

    const staleBytes = Buffer.concat([await readFile(temporaryOutput), Buffer.from(" ")]);
    await writeFile(temporaryOutput, staleBytes);
    assert.throws(
      () => checkDashboardData({ outputPath: temporaryOutput }),
      /snapshot is stale or differs/,
    );
    assert.deepEqual(await readFile(temporaryOutput), staleBytes);
  } finally {
    await rm(temporaryDirectory, { recursive: true, force: true });
  }

  checkDashboardData();
  const first = syncDashboardData();
  const firstBytes = await readFile(DEFAULT_OUTPUT_PATH);
  const firstHash = sha256(firstBytes);
  const second = syncDashboardData();
  const secondBytes = await readFile(DEFAULT_OUTPUT_PATH);
  const payload = JSON.parse(secondBytes.toString("utf8"));

  assert.equal(firstHash, sha256(secondBytes));
  assert.equal(first.outputSha256, second.outputSha256);
  assert.ok(second.outputBytes > 0 && second.outputBytes <= 8 * 1024 * 1024);
  assert.deepEqual(second.counts, {
    equipment: 13,
    daily: 1950,
    monthly: 65,
    topRisk: 50,
    episodes: 629,
    earlyLate: 13,
  });
  assert.equal(payload.meta.unitMode, "unconfirmed/native");
  assert.equal(payload.meta.dateStart, "2024-12-01");
  assert.equal(payload.meta.dateEnd, "2025-04-29");
  assert.equal(payload.meta.sourceArtifacts.length, SOURCE_SPECS.length);
  assert.deepEqual(
    payload.equipment.map((record) => record.id),
    Array.from({ length: 13 }, (_, index) => `EQ-${String(index + 1).padStart(2, "0")}`),
  );

  const metadata = JSON.parse(
    await readFile(
      new URL("../../rtu_efficiency_outputs/analysis_metadata.json", import.meta.url),
      "utf8",
    ),
  );
  for (const artifact of payload.meta.sourceArtifacts) {
    assert.deepEqual(artifact, {
      basename: artifact.basename,
      rows: metadata.artifacts[artifact.basename].rows,
      bytes: metadata.artifacts[artifact.basename].bytes,
      sha256: metadata.artifacts[artifact.basename].sha256,
    });
  }

  const moduleCsv = await readFile(
    new URL("../../rtu_efficiency_outputs/module_diagnostic_summary.csv", import.meta.url),
    "utf8",
  );
  const rawNames = parseCsvDocument(moduleCsv, "module_diagnostic_summary.csv")
    .records.map((record) => record["module(equipment)"]);
  const serialized = secondBytes.toString("utf8");
  for (const rawName of rawNames) assert.ok(!serialized.includes(rawName));
  assert.doesNotMatch(serialized, /\/(?:Users|home|private|tmp|var|etc)\//);
  assert.doesNotMatch(serialized, /module\(equipment\)/);

  const dataDirectory = new URL("../app/data/", import.meta.url);
  const temporaryFiles = (await readdir(dataDirectory)).filter((name) => name.endsWith(".tmp"));
  assert.deepEqual(temporaryFiles, []);
});

test("built worker renders the final Korean read-only dashboard", async () => {
  const response = await render();
  assert.equal(response.status, 200);
  assert.match(response.headers.get("content-type") ?? "", /^text\/html\b/i);

  const html = await response.text();
  assert.match(html, /<html[^>]*lang="ko"/i);
  assert.match(html, /<title>RTU 운전 진단 콘솔<\/title>/i);
  assert.match(html, /설비별 진단 신호를/);
  assert.match(html, /에너지 효율, 고장 또는 규정 위반을 확정하지 않습니다/);
  assert.match(html, /읽기 전용/);
  assert.match(html, /출력 내부 가명 설비 요약/);
  assert.match(html, /EQ-##는 익명화 또는 연결 안전한 식별자가 아니며/);
  assert.match(html, /동반 추적\s*요약과 결합하면 실제 설비명으로 재연결될 수 있습니다/);
  assert.match(html, /공개 릴리스·배포 승인을 받은 자료가 아닙니다/);
  assert.doesNotMatch(html, /비식별 설비 요약|EQ-## 비식별 ID/);
  assert.match(html, /native \/ unconfirmed/);
  assert.match(html, /type="date"/);
  assert.match(html, /최소 위험도/);
  assert.match(html, /최소 저역률 노출률/);
  assert.match(html, /<canvas/i);
  assert.match(html, /aria-live="polite"/);
  assert.match(html, /EQ-01/);
  assert.doesNotMatch(html, /codex-preview|Your site is taking shape|react-loading-skeleton/i);

  const moduleCsv = await readFile(
    new URL("../../rtu_efficiency_outputs/module_diagnostic_summary.csv", import.meta.url),
    "utf8",
  );
  const rawNames = parseCsvDocument(moduleCsv, "module_diagnostic_summary.csv")
    .records.map((record) => record["module(equipment)"]);
  for (const rawName of rawNames) assert.ok(!html.includes(rawName));
});

test("source stays local, pseudonymous, read-only, and free of starter surfaces", async () => {
  const [page, dashboard, layout, css, packageJson, hosting, readme] = await Promise.all([
    readFile(new URL("../app/page.tsx", import.meta.url), "utf8"),
    readFile(new URL("../app/Dashboard.tsx", import.meta.url), "utf8"),
    readFile(new URL("../app/layout.tsx", import.meta.url), "utf8"),
    readFile(new URL("../app/globals.css", import.meta.url), "utf8"),
    readFile(new URL("../package.json", import.meta.url), "utf8"),
    readFile(new URL("../.openai/hosting.json", import.meta.url), "utf8"),
    readFile(new URL("../README.md", import.meta.url), "utf8"),
  ]);

  assert.match(page, /dashboard-data\.json/);
  assert.match(page, /<Dashboard data=/);
  assert.match(layout, /lang="ko"/);
  assert.match(layout, /출력 내부 가명/);
  assert.match(layout, /익명화·공개 배포용이 아닙니다/);
  assert.match(dashboard, /type="date"/);
  assert.match(dashboard, /aria-live="polite"/);
  assert.match(dashboard, /<canvas/);
  assert.match(dashboard, /실제 설비명으로 재연결될 수 있습니다/);
  assert.doesNotMatch(`${dashboard}\n${layout}`, /비식별/);
  assert.match(readme, /출력 내부 가명/);
  assert.match(readme, /저장소 맥락에서 연결 안전한 식별자가 아님/);
  assert.match(readme, /공개 릴리스·배포 승인을 받지 않았으며/);
  assert.match(css, /prefers-reduced-motion:\s*reduce/);
  assert.doesNotMatch(
    `${page}\n${dashboard}\n${layout}`,
    /fetch\(|localStorage|sessionStorage|document\.cookie|chatgpt-auth|signin-with-chatgpt/i,
  );
  assert.doesNotMatch(packageJson, /react-loading-skeleton|drizzle|tailwindcss/);
  assert.deepEqual(JSON.parse(hosting), { d1: null, r2: null });

  await assert.rejects(access(new URL("../app/_sites-preview/SkeletonPreview.tsx", import.meta.url)));
  await assert.rejects(access(new URL("../app/_sites-preview/preview.css", import.meta.url)));
  await assert.rejects(access(new URL("../db/schema.ts", import.meta.url)));
  await assert.rejects(access(new URL("../app/chatgpt-auth.ts", import.meta.url)));
});
