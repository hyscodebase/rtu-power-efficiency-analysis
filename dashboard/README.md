# RTU 운전 진단 콘솔

`UX-001`의 로컬 읽기 전용 대시보드다. 대용량 5초 원본을 브라우저로 전달하지 않고, 상세 분석이 만든 여섯 개 요약 CSV를 검증한 JSON 스냅샷을 사용한다. 스냅샷은 실제 설비명을 직접 포함하지 않지만, `EQ-##`는 이 출력 안에서만 쓰는 결정적 가명이지 익명화된 식별자가 아니다.

이 화면은 설비별 상대 위험도, 저역률·저전압 노출률, 일별 추세, 상위 진단 창과 지속 구간을 탐색한다. 생산량, 정비·고장 라벨, 계측기 사양과 현장 단위가 없으므로 에너지 효율, 고장 또는 규정 위반을 확정하지 않는다.

## 로컬 실행

Node.js 22.13 이상이 필요하다. 저장소 루트에서 상세 분석 결과를 먼저 생성한 뒤 실행한다.

```bash
python3 -m rtu_efficiency_analysis \
  --data-path rtu_data_full.csv \
  --output-dir rtu_efficiency_outputs

cd dashboard
npm ci
npm run dev
```

`npm run dev`와 `npm run build`는 먼저 `npm run sync-data`를 실행한다. 동기화 단계가 `analysis_metadata.json`의 행 수·byte·SHA-256과 실제 CSV를 모두 대조하지 못하면 기존 스냅샷을 교체하지 않고 실패한다. `npm run check-data`는 파일을 덮어쓰지 않고 현재 스냅샷이 동일한 canonical bytes인지 확인하며, CI는 build가 파일을 갱신하기 전에 이 검사를 먼저 실행한다.

## 데이터와 가명 처리 계약

- 입력: `module_diagnostic_summary.csv`, `daily_equipment_metrics.csv`, `monthly_anomaly_exposure.csv`, `top_risk_windows.csv`, `persistent_15min_episodes.csv`, `early_vs_late_30day.csv`
- 출력: `app/data/dashboard-data.json`
- 크기 상한: 8 MiB
- 설비 식별자: 정렬된 원문명을 `EQ-01`부터 순서대로 치환한 출력 내부 가명
- 직접 비포함 정보: 원문 설비명, 절대경로, 5초 원시 계측행
- 연결 가능성: 같은 저장소의 동반 추적 요약 CSV에는 원문 설비명이 있으므로 정렬 규칙과 요약값을 결합하면 `EQ-##`를 실제 설비명으로 재연결할 수 있음
- 보호 한계: `EQ-##`는 익명화되거나 저장소 맥락에서 연결 안전한 식별자가 아님
- 공개 제한: 대시보드와 스냅샷은 공개 릴리스·배포 승인을 받지 않았으며 로컬 검토에만 사용
- 실행 특성: 외부 API, 인증, 쿠키, 브라우저 저장소, 쓰기 기능 없음
- 단위: `unconfirmed/native`; 현장 확인 전 SI 에너지로 해석하지 않음

이 폴더의 `.openai/hosting.json`은 빌드 도구의 프로젝트 형식 파일일 뿐이다. 공개 릴리스·배포·호스팅 승인을 뜻하지 않으며, 현재 프로젝트 방침상 명시적 승인 없이 어떤 형태로도 게시하지 않는다.

## 검증

커밋된 스냅샷의 freshness를 덮어쓰기 전에 먼저 확인한다. `check-data`가 실패했고 upstream 분석을 의도적으로 갱신한 경우에만 `npm run sync-data`로 재생성한 뒤 같은 검증을 다시 수행한다.

```bash
npm run check-data
npx tsc --noEmit
npm run lint
npm test
npm audit --omit=dev
npm audit
```

테스트는 CSV quote/newline 파싱, 스냅샷 결정성·크기·provenance, 원문 설비명과 절대경로의 직접 비노출, 출력 내부 가명과 재연결 한계 문구, 최종 서버 렌더, 읽기 전용 UI 계약을 검사한다. 프로젝트 전체 평가는 저장소 루트의 `python3 scripts/evaluate_project.py` 또는 `--full` 경로에서 실행한다.

관련 기준은 [GOAL.md](../GOAL.md)와 [PROJECT_AUDIT.md](../PROJECT_AUDIT.md)를 따른다.
