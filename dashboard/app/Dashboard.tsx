"use client";

import {
  type CSSProperties,
  useEffect,
  useId,
  useMemo,
  useRef,
  useState,
} from "react";

type NullableNumber = number | null;

export interface DashboardMeta {
  generatedAtUtc: string;
  analysisCodeVersion: string;
  scanFingerprint: string;
  unitMode: string;
  equipmentCount: number;
  dateStart: string;
  dateEnd: string;
  sourceArtifacts: unknown[] | Record<string, unknown>;
}

export interface EquipmentRecord {
  id: string;
  rows: NullableNumber;
  activePowerMean: NullableNumber;
  pfPct: NullableNumber;
  currentUnbalancePct: NullableNumber;
  voltageUnbalancePct: NullableNumber;
  lowPfPct: NullableNumber;
  lowVoltagePct: NullableNumber;
  diagnosticExposurePct: NullableNumber;
}

export interface DailyRecord {
  equipmentId: string;
  date: string;
  activePowerMean: NullableNumber;
  pfPct: NullableNumber;
  lowPfPct: NullableNumber;
  lowVoltagePct: NullableNumber;
  riskMean: NullableNumber;
  relativeExcessNativeHours: NullableNumber;
}

export interface MonthlyRecord {
  equipmentId: string;
  month: string;
  totalRows: NullableNumber;
  lowPfPct: NullableNumber;
  lowVoltagePct: NullableNumber;
}

export interface TopRiskRecord {
  equipmentId: string;
  windowStart: string;
  riskScore: NullableNumber;
  mainReason: string;
  activePowerMean: NullableNumber;
  relativeExcessNativeHours: NullableNumber;
  pfPct: NullableNumber;
  lowPfPct: NullableNumber;
  lowVoltagePct: NullableNumber;
  currentUnbalancePct: NullableNumber;
}

export interface EpisodeRecord {
  equipmentId: string;
  start: string;
  end: string;
  durationMinutes: NullableNumber;
  windows: NullableNumber;
  meanRisk: NullableNumber;
  maxRisk: NullableNumber;
  relativeExcessNativeHours: NullableNumber;
  meanPf: NullableNumber;
  lowPfPct: NullableNumber;
  lowVoltagePct: NullableNumber;
}

export interface EarlyLateRecord {
  equipmentId: string;
  activePowerChangePct: NullableNumber;
  pfChangePp: NullableNumber;
  lowPfChangePp: NullableNumber;
  lowVoltageChangePp: NullableNumber;
}

export interface DashboardData {
  meta: DashboardMeta;
  equipment: EquipmentRecord[];
  daily: DailyRecord[];
  monthly: MonthlyRecord[];
  topRisk: TopRiskRecord[];
  episodes: EpisodeRecord[];
  earlyLate: EarlyLateRecord[];
}

interface TrendDatum {
  date: string;
  risk: number;
  lowPfPct: number;
}

interface EquipmentRank {
  id: string;
  risk: number;
  lowPfPct: number;
  diagnosticExposurePct: number;
  activePowerChangePct: number;
  pfChangePp: number;
}

const numberFormatter = new Intl.NumberFormat("ko-KR", {
  maximumFractionDigits: 0,
});

const decimalFormatter = new Intl.NumberFormat("ko-KR", {
  minimumFractionDigits: 2,
  maximumFractionDigits: 2,
});

function finite(value: NullableNumber | undefined): number {
  return typeof value === "number" && Number.isFinite(value) ? value : 0;
}

function mean(values: number[]): number {
  return values.length
    ? values.reduce((total, value) => total + value, 0) / values.length
    : 0;
}

function formatNumber(value: NullableNumber | undefined): string {
  return numberFormatter.format(finite(value));
}

function formatDecimal(value: NullableNumber | undefined): string {
  return decimalFormatter.format(finite(value));
}

function formatPercent(value: NullableNumber | undefined): string {
  const numeric = finite(value);
  const digits = Math.abs(numeric) < 1 && numeric !== 0 ? 2 : 1;
  return `${numeric.toFixed(digits)}%`;
}

function formatSigned(value: NullableNumber | undefined, suffix: string): string {
  const numeric = finite(value);
  return `${numeric > 0 ? "+" : ""}${numeric.toFixed(2)}${suffix}`;
}

function formatDate(value: string): string {
  const [year, month, day] = value.slice(0, 10).split("-");
  return year && month && day ? `${year}.${month}.${day}` : value;
}

function formatDateTime(value: string): string {
  const [date, time = ""] = value.split(" ");
  return `${formatDate(date)} ${time.slice(0, 5)}`.trim();
}

function compactHash(value: string): string {
  return value.length > 18 ? `${value.slice(0, 10)}…${value.slice(-8)}` : value;
}

function inDateRange(value: string, start: string, end: string): boolean {
  const date = value.slice(0, 10);
  return (!start || date >= start) && (!end || date <= end);
}

function inMonthRange(value: string, start: string, end: string): boolean {
  const month = value.slice(0, 7);
  return (
    (!start || month >= start.slice(0, 7)) &&
    (!end || month <= end.slice(0, 7))
  );
}

function reasonLabel(value: string): string {
  const labels: Record<string, string> = {
    "low aggregated PF": "집계 역률 낮음",
    "high reactive ratio": "무효전력 비율 높음",
    "relative excess load": "상대 부하 초과",
    "current imbalance": "전류 불평형 큼",
    "line voltage imbalance": "선간전압 불평형 큼",
    "low phase voltage exposure": "저전압 노출",
  };

  return value
    .split(",")
    .map((reason) => labels[reason.trim()] ?? reason.trim())
    .filter(Boolean)
    .join(" · ");
}

function sourceArtifactCount(sourceArtifacts: DashboardMeta["sourceArtifacts"]): number {
  return Array.isArray(sourceArtifacts)
    ? sourceArtifacts.length
    : Object.keys(sourceArtifacts ?? {}).length;
}

function TrendCanvas({ data }: { data: TrendDatum[] }) {
  const canvasRef = useRef<HTMLCanvasElement>(null);
  const descriptionId = useId();

  useEffect(() => {
    const canvas = canvasRef.current;
    if (!canvas) return;

    const draw = () => {
      const parentWidth = canvas.parentElement?.getBoundingClientRect().width ?? 0;
      const width = Math.max(320, Math.floor(parentWidth));
      const height = width < 560 ? 260 : 320;
      const dpr = Math.min(window.devicePixelRatio || 1, 2);
      const context = canvas.getContext("2d");
      if (!context) return;

      canvas.width = Math.floor(width * dpr);
      canvas.height = Math.floor(height * dpr);
      canvas.style.width = `${width}px`;
      canvas.style.height = `${height}px`;
      context.setTransform(dpr, 0, 0, dpr, 0, 0);
      context.clearRect(0, 0, width, height);

      const styles = getComputedStyle(document.documentElement);
      const inkMuted = styles.getPropertyValue("--ink-muted").trim() || "#64706a";
      const grid = styles.getPropertyValue("--line-soft").trim() || "#dfe5df";
      const riskColor = styles.getPropertyValue("--accent").trim() || "#176b58";
      const pfColor = styles.getPropertyValue("--signal").trim() || "#b87320";
      const panel = styles.getPropertyValue("--panel").trim() || "#fbfcf9";
      const padding = { top: 20, right: 45, bottom: 34, left: 45 };
      const plotWidth = width - padding.left - padding.right;
      const plotHeight = height - padding.top - padding.bottom;

      context.fillStyle = panel;
      context.fillRect(0, 0, width, height);
      context.font = "11px ui-monospace, SFMono-Regular, Menlo, monospace";
      context.textBaseline = "middle";

      if (!data.length) {
        context.fillStyle = inkMuted;
        context.textAlign = "center";
        context.fillText("현재 필터에 해당하는 일별 데이터가 없습니다.", width / 2, height / 2);
        return;
      }

      const riskMaxRaw = Math.max(...data.map((item) => item.risk), 1);
      const riskMax = Math.ceil(riskMaxRaw * 4) / 4;
      const x = (index: number) =>
        data.length === 1
          ? padding.left + plotWidth / 2
          : padding.left + (index / (data.length - 1)) * plotWidth;
      const yRisk = (value: number) =>
        padding.top + plotHeight - (value / riskMax) * plotHeight;
      const yPf = (value: number) =>
        padding.top + plotHeight - (Math.min(100, Math.max(0, value)) / 100) * plotHeight;

      for (let index = 0; index <= 4; index += 1) {
        const y = padding.top + (index / 4) * plotHeight;
        context.beginPath();
        context.strokeStyle = grid;
        context.lineWidth = 1;
        context.moveTo(padding.left, y + 0.5);
        context.lineTo(width - padding.right, y + 0.5);
        context.stroke();

        context.fillStyle = inkMuted;
        context.textAlign = "right";
        context.fillText(((1 - index / 4) * riskMax).toFixed(2), padding.left - 8, y);
        context.textAlign = "left";
        context.fillText(`${Math.round((1 - index / 4) * 100)}%`, width - padding.right + 8, y);
      }

      const tickIndexes = Array.from(
        new Set([0, Math.floor((data.length - 1) / 2), data.length - 1]),
      );
      context.fillStyle = inkMuted;
      tickIndexes.forEach((index, tickPosition) => {
        context.textAlign = tickPosition === 0 ? "left" : tickPosition === tickIndexes.length - 1 ? "right" : "center";
        context.fillText(formatDate(data[index].date).slice(5), x(index), height - 13);
      });

      const drawSeries = (
        accessor: (item: TrendDatum) => number,
        yScale: (value: number) => number,
        color: string,
      ) => {
        context.beginPath();
        data.forEach((item, index) => {
          const pointX = x(index);
          const pointY = yScale(accessor(item));
          if (index === 0) context.moveTo(pointX, pointY);
          else context.lineTo(pointX, pointY);
        });
        context.strokeStyle = color;
        context.lineWidth = 2;
        context.lineCap = "round";
        context.lineJoin = "round";
        context.stroke();
      };

      drawSeries((item) => item.risk, yRisk, riskColor);
      drawSeries((item) => item.lowPfPct, yPf, pfColor);
    };

    draw();
    const resizeObserver = new ResizeObserver(draw);
    if (canvas.parentElement) resizeObserver.observe(canvas.parentElement);
    return () => resizeObserver.disconnect();
  }, [data]);

  const first = data[0];
  const last = data[data.length - 1];
  const accessibleSummary = data.length
    ? `${formatDate(first.date)}부터 ${formatDate(last.date)}까지 ${data.length}일의 평균 진단 위험도와 저역률 노출률 추세입니다. 평균 위험도 ${formatDecimal(mean(data.map((item) => item.risk)))}, 평균 저역률 노출률 ${formatPercent(mean(data.map((item) => item.lowPfPct)))}입니다.`
    : "현재 필터에 해당하는 일별 추세 데이터가 없습니다.";

  return (
    <>
      <div className="chart-legend" aria-hidden="true">
        <span><i className="legend-mark legend-risk" />평균 진단 위험도 <small>왼쪽 축</small></span>
        <span><i className="legend-mark legend-pf" />저역률 노출률 <small>오른쪽 축</small></span>
      </div>
      <div className="chart-frame">
        <canvas
          ref={canvasRef}
          width={960}
          height={320}
          role="img"
          aria-label="일별 평균 진단 위험도와 저역률 노출률 선형 차트"
          aria-describedby={descriptionId}
        />
      </div>
      <p id={descriptionId} className="chart-caption">{accessibleSummary}</p>
      <details className="data-disclosure">
        <summary>차트 데이터 표로 보기</summary>
        <div className="table-scroll compact-table">
          <table>
            <thead>
              <tr>
                <th scope="col">날짜</th>
                <th scope="col" className="numeric">평균 위험도</th>
                <th scope="col" className="numeric">저역률 노출률</th>
              </tr>
            </thead>
            <tbody>
              {data.map((item) => (
                <tr key={item.date}>
                  <th scope="row">{formatDate(item.date)}</th>
                  <td className="numeric mono">{formatDecimal(item.risk)}</td>
                  <td className="numeric mono">{formatPercent(item.lowPfPct)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </details>
    </>
  );
}

export function Dashboard({ data }: { data: DashboardData }) {
  const startBound = data.meta.dateStart || data.daily[0]?.date || "";
  const endBound = data.meta.dateEnd || data.daily.at(-1)?.date || "";
  const [equipmentId, setEquipmentId] = useState("all");
  const [dateStart, setDateStart] = useState(startBound);
  const [dateEnd, setDateEnd] = useState(endBound);
  const [minimumRisk, setMinimumRisk] = useState(0);
  const [minimumPfExposure, setMinimumPfExposure] = useState(0);

  const equipment = useMemo(
    () => [...data.equipment].sort((a, b) => a.id.localeCompare(b.id, "ko", { numeric: true })),
    [data.equipment],
  );

  const selectedEquipment = useMemo(
    () =>
      equipmentId === "all"
        ? equipment
        : equipment.filter((item) => item.id === equipmentId),
    [equipment, equipmentId],
  );

  const filteredDaily = useMemo(
    () =>
      data.daily.filter(
        (item) =>
          (equipmentId === "all" || item.equipmentId === equipmentId) &&
          inDateRange(item.date, dateStart, dateEnd),
      ),
    [data.daily, equipmentId, dateStart, dateEnd],
  );

  const trend = useMemo(() => {
    const byDate = new Map<string, { risk: number[]; lowPfPct: number[] }>();
    filteredDaily.forEach((item) => {
      const entry = byDate.get(item.date) ?? { risk: [], lowPfPct: [] };
      entry.risk.push(finite(item.riskMean));
      entry.lowPfPct.push(finite(item.lowPfPct));
      byDate.set(item.date, entry);
    });
    return Array.from(byDate, ([date, values]) => ({
      date,
      risk: mean(values.risk),
      lowPfPct: mean(values.lowPfPct),
    })).sort((a, b) => a.date.localeCompare(b.date));
  }, [filteredDaily]);

  const filteredMonthly = useMemo(
    () =>
      data.monthly.filter(
        (item) =>
          (equipmentId === "all" || item.equipmentId === equipmentId) &&
          inMonthRange(item.month, dateStart, dateEnd),
      ),
    [data.monthly, equipmentId, dateStart, dateEnd],
  );

  const filteredTopRisk = useMemo(
    () =>
      data.topRisk
        .filter(
          (item) =>
            (equipmentId === "all" || item.equipmentId === equipmentId) &&
            inDateRange(item.windowStart, dateStart, dateEnd) &&
            finite(item.riskScore) >= minimumRisk &&
            finite(item.lowPfPct) >= minimumPfExposure,
        )
        .sort((a, b) => finite(b.riskScore) - finite(a.riskScore)),
    [data.topRisk, equipmentId, dateStart, dateEnd, minimumRisk, minimumPfExposure],
  );

  const filteredEpisodes = useMemo(
    () =>
      data.episodes
        .filter(
          (item) =>
            (equipmentId === "all" || item.equipmentId === equipmentId) &&
            inDateRange(item.start, dateStart, dateEnd) &&
            finite(item.maxRisk) >= minimumRisk &&
            finite(item.lowPfPct) >= minimumPfExposure,
        )
        .sort((a, b) => finite(b.maxRisk) - finite(a.maxRisk)),
    [data.episodes, equipmentId, dateStart, dateEnd, minimumRisk, minimumPfExposure],
  );

  const ranking = useMemo<EquipmentRank[]>(() => {
    const earlyLateById = new Map(data.earlyLate.map((item) => [item.equipmentId, item]));
    return selectedEquipment
      .map((item) => {
        const daily = filteredDaily.filter((row) => row.equipmentId === item.id);
        const comparison = earlyLateById.get(item.id);
        return {
          id: item.id,
          risk: mean(daily.map((row) => finite(row.riskMean))),
          lowPfPct: daily.length
            ? mean(daily.map((row) => finite(row.lowPfPct)))
            : finite(item.lowPfPct),
          diagnosticExposurePct: finite(item.diagnosticExposurePct),
          activePowerChangePct: finite(comparison?.activePowerChangePct),
          pfChangePp: finite(comparison?.pfChangePp),
        };
      })
      .sort((a, b) => b.risk - a.risk);
  }, [data.earlyLate, selectedEquipment, filteredDaily]);

  const months = useMemo(
    () => Array.from(new Set(filteredMonthly.map((item) => item.month))).sort(),
    [filteredMonthly],
  );

  const monthlyByKey = useMemo(
    () => new Map(filteredMonthly.map((item) => [`${item.equipmentId}:${item.month}`, item])),
    [filteredMonthly],
  );

  const averageRisk = mean(filteredDaily.map((item) => finite(item.riskMean)));
  const averagePfExposure = mean(filteredDaily.map((item) => finite(item.lowPfPct)));
  const uniqueDays = new Set(filteredDaily.map((item) => item.date)).size;
  const rankingMax = Math.max(...ranking.map((item) => item.risk), 0.001);
  const unitMode = data.meta.unitMode === "unconfirmed/native"
    ? "native / unconfirmed"
    : data.meta.unitMode || "native / unconfirmed";

  const resetFilters = () => {
    setEquipmentId("all");
    setDateStart(startBound);
    setDateEnd(endBound);
    setMinimumRisk(0);
    setMinimumPfExposure(0);
  };

  const resultSummary = `설비 ${selectedEquipment.length}대, ${uniqueDays}일, 위험 창 ${filteredTopRisk.length}건, 지속 구간 ${filteredEpisodes.length}건`;

  return (
    <>
      <a className="skip-link" href="#dashboard-content">본문으로 건너뛰기</a>
      <main id="dashboard-content" className="dashboard-shell">
        <header className="site-header">
          <div className="brand-lockup" aria-label="RTU 운전 진단 콘솔">
            <span className="brand-code">RTU / DIAG</span>
            <span className="brand-title">운전 진단 콘솔</span>
          </div>
          <div className="system-status" aria-label="시스템 상태">
            <span><i className="status-dot" aria-hidden="true" />읽기 전용</span>
            <span>로컬 요약</span>
            <span>단위 {unitMode}</span>
          </div>
        </header>

        <section className="hero" aria-labelledby="page-title">
          <div className="hero-copy">
            <p className="eyebrow">출력 내부 가명 설비 요약 · {formatDate(startBound)}—{formatDate(endBound)}</p>
            <h1 id="page-title">설비별 진단 신호를<br />한 화면에서 비교합니다.</h1>
            <p className="hero-description">
              상대 위험도, 저역률·저전압 노출률, 지속 구간을 함께 살펴보고 점검 순서를 좁히는 로컬 탐색 화면입니다.
            </p>
          </div>
          <aside className="limit-panel" aria-labelledby="limit-title">
            <p className="panel-kicker" id="limit-title">진단 한계 / 반드시 확인</p>
            <p>
              생산량, 정비·고장 라벨, 계측기 사양과 현장 단위가 없습니다. 따라서 이 화면은
              <strong> 에너지 효율, 고장 또는 규정 위반을 확정하지 않습니다.</strong>
            </p>
            <dl className="limit-facts">
              <div><dt>UNIT</dt><dd>native / unconfirmed</dd></div>
              <div><dt>SCOPE</dt><dd>{formatNumber(data.meta.equipmentCount)} equipment summaries</dd></div>
            </dl>
          </aside>
        </section>

        <section className="filter-console" aria-labelledby="filter-title">
          <div className="section-index">
            <span>CONTROL / 01</span>
            <h2 id="filter-title">진단 범위</h2>
          </div>
          <fieldset className="filter-grid">
            <legend className="sr-only">설비, 기간 및 최소 진단 기준 필터</legend>
            <label className="control-field">
              <span>설비</span>
              <select value={equipmentId} onChange={(event) => setEquipmentId(event.target.value)}>
                <option value="all">전체 설비 ({equipment.length})</option>
                {equipment.map((item) => (
                  <option key={item.id} value={item.id}>{item.id}</option>
                ))}
              </select>
            </label>
            <label className="control-field">
              <span>시작일</span>
              <input
                type="date"
                min={startBound}
                max={dateEnd || endBound}
                value={dateStart}
                onChange={(event) => setDateStart(event.target.value)}
              />
            </label>
            <label className="control-field">
              <span>종료일</span>
              <input
                type="date"
                min={dateStart || startBound}
                max={endBound}
                value={dateEnd}
                onChange={(event) => setDateEnd(event.target.value)}
              />
            </label>
            <label className="control-field number-control">
              <span>최소 위험도</span>
              <input
                type="number"
                inputMode="decimal"
                min="0"
                step="0.05"
                value={minimumRisk}
                onChange={(event) => setMinimumRisk(Math.max(0, Number(event.target.value) || 0))}
              />
            </label>
            <label className="control-field number-control">
              <span>최소 저역률 노출률</span>
              <span className="input-suffix">
                <input
                  type="number"
                  inputMode="decimal"
                  min="0"
                  max="100"
                  step="0.1"
                  value={minimumPfExposure}
                  onChange={(event) => setMinimumPfExposure(Math.min(100, Math.max(0, Number(event.target.value) || 0)))}
                />
                <b aria-hidden="true">%</b>
              </span>
            </label>
            <button type="button" className="reset-button" onClick={resetFilters}>필터 초기화</button>
          </fieldset>
          <p className="filter-result" aria-live="polite">{resultSummary}</p>
        </section>

        <section className="kpi-grid" aria-label="선택 범위 핵심 지표">
          <article className="kpi-card">
            <p>설비</p>
            <strong>{selectedEquipment.length}<small>대</small></strong>
            <span>출력 내부 가명 대상</span>
          </article>
          <article className="kpi-card">
            <p>관측 일수</p>
            <strong>{uniqueDays}<small>일</small></strong>
            <span>선택 기간 내 유효 일자</span>
          </article>
          <article className="kpi-card accent-card">
            <p>평균 진단 위험도</p>
            <strong>{formatDecimal(averageRisk)}</strong>
            <span>설비·일 평균 상대 점수</span>
          </article>
          <article className="kpi-card signal-card">
            <p>평균 저역률 노출률</p>
            <strong>{formatPercent(averagePfExposure)}</strong>
            <span>임계값 미만 행 비율</span>
          </article>
        </section>

        <section className="content-panel trend-panel" aria-labelledby="trend-title">
          <div className="panel-heading">
            <div>
              <p className="panel-kicker">TREND / 02</p>
              <h2 id="trend-title">일별 진단 추세</h2>
            </div>
            <p>전체 설비 선택 시 날짜별 설비 평균 · 위험도는 상대 점수</p>
          </div>
          <TrendCanvas data={trend} />
        </section>

        <section className="content-panel" aria-labelledby="ranking-title">
          <div className="panel-heading">
            <div>
              <p className="panel-kicker">RANK / 03</p>
              <h2 id="ranking-title">설비 비교 순위</h2>
            </div>
            <p>선택 기간 평균 위험도 내림차순 · 초기 30일 대비 최근 30일 변화</p>
          </div>
          <div className="ranking-list" role="list" aria-label="설비별 평균 진단 위험도 순위">
            {ranking.map((item, index) => (
              <article className="ranking-row" role="listitem" key={item.id}>
                <div className="rank-identity"><span>{String(index + 1).padStart(2, "0")}</span><strong>{item.id}</strong></div>
                <div className="risk-bar-group">
                  <div className="risk-bar-label"><span>평균 위험도</span><strong>{formatDecimal(item.risk)}</strong></div>
                  <div className="risk-bar-track" aria-hidden="true">
                    <i style={{ "--bar-size": `${Math.max(2, (item.risk / rankingMax) * 100)}%` } as CSSProperties} />
                  </div>
                </div>
                <dl className="rank-metrics">
                  <div><dt>PF 노출</dt><dd>{formatPercent(item.lowPfPct)}</dd></div>
                  <div><dt>진단 노출</dt><dd>{formatPercent(item.diagnosticExposurePct)}</dd></div>
                  <div><dt>전력 변화</dt><dd>{formatSigned(item.activePowerChangePct, "%")}</dd></div>
                  <div><dt>PF 변화</dt><dd>{formatSigned(item.pfChangePp, "pp")}</dd></div>
                </dl>
              </article>
            ))}
            {!ranking.length && <p className="empty-state">선택 범위에 설비 데이터가 없습니다.</p>}
          </div>
        </section>

        <section className="content-panel" aria-labelledby="monthly-title">
          <div className="panel-heading">
            <div>
              <p className="panel-kicker">EXPOSURE / 04</p>
              <h2 id="monthly-title">월별 저역률 노출 맵</h2>
            </div>
            <p>색이 진할수록 PF 임계값 미만 행 비율이 큼 · 셀 안에 PF / 저전압 표시</p>
          </div>
          <div className="exposure-scroll" tabIndex={0} aria-label="월별 노출 맵, 가로로 스크롤 가능">
            <div
              className="exposure-grid"
              style={{ "--month-count": Math.max(months.length, 1) } as CSSProperties}
            >
              <div className="exposure-corner">설비 / 월</div>
              {months.map((month) => <div className="month-heading" key={month}>{month}</div>)}
              {selectedEquipment.flatMap((item) => [
                <div className="equipment-heading" key={`${item.id}:label`}>{item.id}</div>,
                ...months.map((month) => {
                  const record = monthlyByKey.get(`${item.id}:${month}`);
                  const lowPf = finite(record?.lowPfPct);
                  const intensity = Math.min(0.82, 0.05 + lowPf / 7);
                  return (
                    <div
                      className="exposure-cell"
                      key={`${item.id}:${month}`}
                      style={{ "--cell-intensity": intensity } as CSSProperties}
                      title={`${item.id} ${month}: 저역률 ${formatPercent(lowPf)}, 저전압 ${formatPercent(record?.lowVoltagePct)}`}
                      role="img"
                      aria-label={`${item.id} ${month}: 저역률 노출률 ${formatPercent(lowPf)}, 저전압 노출률 ${formatPercent(record?.lowVoltagePct)}`}
                    >
                      {record ? (
                        <><strong>{formatPercent(lowPf)}</strong><span>V {formatPercent(record.lowVoltagePct)}</span></>
                      ) : <span>—</span>}
                    </div>
                  );
                }),
              ])}
            </div>
            {!months.length && <p className="empty-state">선택 기간에 월별 데이터가 없습니다.</p>}
          </div>
          <div className="exposure-key" aria-hidden="true"><span>낮음</span><i /><i /><i /><i /><span>높음</span></div>
        </section>

        <section className="content-panel" aria-labelledby="windows-title">
          <div className="panel-heading">
            <div>
              <p className="panel-kicker">WINDOWS / 05</p>
              <h2 id="windows-title">상위 진단 창</h2>
            </div>
            <p>필터 일치 {filteredTopRisk.length}건 · 위험도 순 상위 20건 표시</p>
          </div>
          <div className="table-scroll" tabIndex={0} aria-label="상위 진단 창 표, 가로로 스크롤 가능">
            <table>
              <thead>
                <tr>
                  <th scope="col">설비</th>
                  <th scope="col">시작 시각</th>
                  <th scope="col" className="numeric">위험도</th>
                  <th scope="col">주요 신호</th>
                  <th scope="col" className="numeric">PF</th>
                  <th scope="col" className="numeric">저역률 노출</th>
                  <th scope="col" className="numeric">전류 불평형</th>
                  <th scope="col" className="numeric">상대 초과량</th>
                </tr>
              </thead>
              <tbody>
                {filteredTopRisk.slice(0, 20).map((item) => (
                  <tr key={`${item.equipmentId}:${item.windowStart}`}>
                    <th scope="row"><span className="equipment-token">{item.equipmentId}</span></th>
                    <td className="mono nowrap">{formatDateTime(item.windowStart)}</td>
                    <td className="numeric"><strong className="risk-value">{formatDecimal(item.riskScore)}</strong></td>
                    <td className="reason-cell">{reasonLabel(item.mainReason)}</td>
                    <td className="numeric mono">{formatPercent(item.pfPct)}</td>
                    <td className="numeric mono">{formatPercent(item.lowPfPct)}</td>
                    <td className="numeric mono">{formatPercent(item.currentUnbalancePct)}</td>
                    <td className="numeric mono">{formatDecimal(item.relativeExcessNativeHours)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
            {!filteredTopRisk.length && <p className="empty-state">현재 기준을 충족하는 진단 창이 없습니다.</p>}
          </div>
        </section>

        <section className="content-panel" aria-labelledby="episodes-title">
          <div className="panel-heading">
            <div>
              <p className="panel-kicker">EPISODES / 06</p>
              <h2 id="episodes-title">지속 진단 구간</h2>
            </div>
            <p>연속된 15분 창 묶음 · 필터 일치 {filteredEpisodes.length}건</p>
          </div>
          <div className="episode-grid">
            {filteredEpisodes.slice(0, 12).map((item) => (
              <article className="episode-card" key={`${item.equipmentId}:${item.start}`}>
                <div className="episode-head">
                  <span className="equipment-token">{item.equipmentId}</span>
                  <strong>{formatNumber(item.durationMinutes)}분</strong>
                </div>
                <p>{formatDateTime(item.start)}<br /><span>→ {formatDateTime(item.end)}</span></p>
                <dl>
                  <div><dt>최대 위험도</dt><dd>{formatDecimal(item.maxRisk)}</dd></div>
                  <div><dt>평균 위험도</dt><dd>{formatDecimal(item.meanRisk)}</dd></div>
                  <div><dt>연속 창</dt><dd>{formatNumber(item.windows)}</dd></div>
                  <div><dt>저역률 노출</dt><dd>{formatPercent(item.lowPfPct)}</dd></div>
                </dl>
              </article>
            ))}
            {!filteredEpisodes.length && <p className="empty-state">현재 기준을 충족하는 지속 구간이 없습니다.</p>}
          </div>
        </section>

        <footer className="provenance" aria-labelledby="provenance-title">
          <div>
            <p className="panel-kicker">PROVENANCE / 07</p>
            <h2 id="provenance-title">출처·단위·가명 처리 한계</h2>
            <p className="provenance-copy">
              이 화면은 사전 생성된 출력 내부 가명 요약 JSON만 읽습니다. 원본 5초 계측행과 실제 설비명은 이 파일에
              직접 포함되지 않습니다. 그러나 EQ-##는 익명화 또는 연결 안전한 식별자가 아니며, 저장소의 동반 추적
              요약과 결합하면 실제 설비명으로 재연결될 수 있습니다. 외부 API 호출·인증·브라우저 저장소를 사용하지
              않지만, 공개 릴리스·배포 승인을 받은 자료가 아닙니다.
            </p>
          </div>
          <dl className="provenance-grid">
            <div><dt>단위 계약</dt><dd>{unitMode}<small>현장 확인 전 SI 해석 금지</small></dd></div>
            <div><dt>생성 시각 UTC</dt><dd className="mono">{data.meta.generatedAtUtc || "—"}</dd></div>
            <div><dt>분석 코드</dt><dd className="mono">{data.meta.analysisCodeVersion || "—"}</dd></div>
            <div><dt>scan fingerprint</dt><dd className="mono" title={data.meta.scanFingerprint}>{compactHash(data.meta.scanFingerprint || "—")}</dd></div>
            <div><dt>결속 산출물</dt><dd>{sourceArtifactCount(data.meta.sourceArtifacts)}개 요약 파일</dd></div>
            <div><dt>가명 처리</dt><dd>EQ-## 출력 내부 가명<small>직접 원문명 생략 · 재연결 가능</small></dd></div>
          </dl>
          <p className="footer-note">LOCAL PSEUDONYMOUS VIEW · READ ONLY · NOT APPROVED FOR PUBLIC RELEASE OR DEPLOYMENT</p>
        </footer>
      </main>
    </>
  );
}
