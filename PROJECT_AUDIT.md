# 프로젝트 감사·우선순위·평가

마지막 갱신: 2026-07-14 (Asia/Seoul)

## 현재 상태

- 초기 Git 상태: `main...origin/main`, 변경 없음
- Git 추적 파일: 73개
- 로컬 작업공간: 약 6.4 GiB
- 원본 CSV: 4,909,245,995 bytes, Git 제외
- Release ZIP: 1,546,475,080 bytes, Git 제외, SHA-256 검증 통과
- Python/Notebook/JSON/shell 구문 검사: 통과
- 저장된 Notebook output/error: 없음 (코드 변경 전 단위 라벨과 원시 preview 제거)
- 전자책: 121쪽, schema v2 manifest가 원고·그림·도구·PDF·QA·시각 검수 해시를 결속
- Codex: `codex-cli 0.144.3`, `goals stable true`
- 최신 전체 평가: 141개 non-ignored 파일, 28 PASS, 0 WARN, 0 FAIL

## 평가 기준과 초기 점수

| 영역 | 배점 | 초기 | 근거 |
|---|---:|---:|---|
| 데이터 보안·공개 범위 | 20 | 6 | 문서는 비공개라고 하나 원격 저장소는 PUBLIC |
| 분석 정확성·주장 타당성 | 20 | 12 | 진단 한계는 설명하지만 단위·시간대·정답 라벨이 미확정 |
| 재현성·출처 추적 | 20 | 9 | 데이터 해시는 있으나 캐시 지문과 산출물 provenance가 불완전 |
| 자동 검증·테스트 | 15 | 2 | 테스트·CI·통합 평가기가 없음 |
| 문서·라이선스 | 15 | 10 | 문서는 풍부하나 다운로드 경로와 공개 상태가 불일치하고 프로젝트 라이선스 없음 |
| 저장소·산출물 무결성 | 10 | 9 | 대용량 파일 ignore와 PDF QA가 작동하며 Git 상태가 깨끗함 |
| **합계** | **100** | **48** | P0 해결과 자동 검증 도입 후 재평가 |

점수는 기능 수가 아니라 검증 가능한 신뢰도를 평가한다. 항목 완료 시 증거가 있는 영역만 올린다.

현재 점수: **81/100**. 현재 영역별 점수는 데이터 보안 6, 분석 정확성 18, 재현성 20, 자동 검증 15, 문서·라이선스 12, 산출물 무결성 10이다. `SCI-001`과 `DATA-001`은 미확정 단위·시간축을 정직하게 제한했고, `REPRO-002`는 새 clone 실행 순서를 복구했다. `EDA-001`은 청크 경계와 무관한 전역 표본 및 행 수 가중 시간별 전류 평균으로 기초 EDA의 정확성을 높였다. `DATA-002`는 정확한 19열 순서와 선두 4,096행의 bounded preflight에 더해 모든 후속 청크를 wide/lossless 형태로 검증한 뒤에만 consumer dtype으로 정규화한다. 상세 분석은 import-safe 공통 scanner/CLI를 통해 `localtime`의 정확한 N-1 인접 구간만 좌측 직사각형으로 적분하고, 이상 원시행은 정확한 일치 건수를 유지하면서 source 순서 최대 100,000행만 원자적 CSV로 제한 저장한다. 현재 64,963개는 모두 보존됐고 drop은 0이며, 월별 노출률은 전수 window 카운터에서 계산한다. cache 이후 점수·요약·검증·11개 CSV export도 별도 import-safe 모듈이 담당하며, downstream metadata가 scan provenance와 네 cache artifact, 분석 코드·설정·단위·환경, 11개 결과 해시를 결속한다. 동일 모듈의 CLI는 Notebook 없이 scan→점수·검증→11표 export를 한 명령으로 실행하고, 배타 잠금과 metadata-last commit marker로 동시 writer와 실패를 제어한다. `SENS-001`은 187,200개 window의 canonical 점수를 기준으로 18개 가중치·3개 decision 시나리오의 순위 안정성을 검증하며, 결과 변조·stale source·동시 writer를 metadata commit 전에 차단한다. `REPORT-001`은 metadata-bound 일별 valid-window·월별 all-window 요약만으로 연속 월 상대 변화와 coverage-aware screening을 만들고 실제 숫자 산출물 전체를 로컬·Git 제외로 제한한다. 다운로드 경로는 ZIP과 기존·신규 CSV를 모두 해시와 schema로 검증한다. 전자책은 단일 명령 빌드와 schema v2 해시 결속, 70개 쪽수 목차 링크의 2단계 검증, native MathML 수식, 전 페이지 QA·시각 승인을 갖췄다. 대시보드는 검증된 여섯 요약표만 출력 내부 가명 스냅샷으로 변환해 로컬 읽기 전용 탐색을 제공한다. `EQ-##`는 저장소 문맥에서 역연결 가능하므로 익명화·공개 안전으로 간주하지 않는다. CI/evaluator는 PUBLIC 상태, write 권한, privileged event, secret context, 원본 다운로드와 민감 요약 staging을 fail-closed 처리한다. Python 126개와 대시보드 4개 회귀 테스트가 통과한다. P0 공개 범위가 해결되기 전에는 데이터 보안 영역을 올리지 않는다.

## 우선순위 작업표

상태: `READY`, `IN_PROGRESS`, `BLOCKED`, `DONE`

| ID | 우선순위 | 상태 | 작업 | 완료 증거 |
|---|---|---|---|---|
| SEC-001 | P0 | BLOCKED | 원격 저장소가 문서의 비공개 방침과 달리 PUBLIC인 상태를 사용자가 결정: PRIVATE 복구 또는 공개용 익명화·문서 전환 | 2026-07-14 EBOOK-002 후 `gh repo view ... --json visibility` 재확인 결과 `PUBLIC`; 외부 상태 변경 승인 필요 |
| SEC-GATE-001 | P1 | DONE | 공개 범위 결정 전 CI·staging·credential 경로를 fail-closed로 제한 | checkout credential 비보존, 최소 read 권한, write/secret/`pull_request_target`/원본 다운로드 금지, PUBLIC workflow 최종 실패, SEC-001 중 민감 summary staging 차단; HTML 포함 110개 텍스트 secret scan과 우회 회귀 5개 PASS |
| REPRO-001 | P1 | DONE | 상세 분석 캐시에 원본 SHA, 전체 파라미터, 코드/스키마 버전, 의존성 지문을 포함하고 변경 시 무효화 | PF 임계값·schema/code 변경 회귀 테스트 cache miss; 코드·CSV 산출물 4개의 byte/SHA/row 결속 schema-aware v9 전수 재생성 후 fingerprint `7cd76395...b816` cache hit 재검증 |
| SCI-001 | P1 | DONE | `activePower=W`, `accumActiveEnergy=Wh` 가정을 제거하거나 현장 단위 설정으로 명시하고 kWh/assertion을 조건화 | 기본 `UnitConfig()`는 native/unconfirmed; 확인 모드만 SI 변환·assertion; v9 전수 재생성 및 단위 회귀 4개 통과 |
| REPRO-002 | P1 | DONE | `RTU_DATA_EDA.ipynb`가 새 clone에서 ignore된 CSV를 먼저 읽지 않고 생성부터 실행하도록 수정 | 첫 셀 bootstrap, `--skip-notebook`, 빈 output temp 통합·비덮어쓰기 테스트 4개 통과 |
| DATA-001 | P1 | DONE | `timestamp`의 +8h/+7h 변화와 2025-03-09 rollback/중복 키 정책을 명문화하고 소비 코드에 적용 | 13개 rollback, excess 9,360건, 18,720 참여행 자동 검사 5개 및 report generator 동기화 통과 |
| VALID-001 | P1 | BLOCKED | 현장 계측 단위·사양, 생산량/처리량, 고장/점검 라벨을 확보해 ‘효율’ 및 위험 점수를 검증 | 사용자/현장 메타데이터 필요 |
| DIST-001 | P1 | BLOCKED | 문서의 `dataset-v1.0` Release가 존재하지 않는 문제를 해결하거나 다운로드 문서를 실제 배포 방식으로 변경 | 2026-07-14 EBOOK-002 후 `gh release view dataset-v1.0` 재확인 결과 `release not found`; 배포 결정 필요 |
| LEGAL-001 | P1 | BLOCKED | 코드·데이터·전자책 라이선스/NOTICE와 공개 허용 범위를 결정 | 권리 보유자 결정 필요 |
| QA-001 | P1 | DONE | 전자책 QA 문구를 실제 자동 검사 범위에 맞추고 contact sheet/글리프/overflow/링크 검사를 보강 | 121쪽 전수 595×842 렌더, 빈/edge/overflow/glyph/link 실패 0, 7개 contact sheet와 변경 페이지 100–106 원본 해상도 시각 승인 PASS |
| EBOOK-001 | P1 | DONE | 원고→HTML→PDF→QA→manifest를 한 명령으로 생성하고 각 단계 해시·렌더러 버전으로 결속 | schema v2 fingerprint `c80cde1f...0021`; PDF SHA `500c4640...378a`, raster SHA `a89c560a...dde6`, HTML/QA/도구 해시 결속 및 롤백·build lock 검증 |
| AUTO-001 | P1 | DONE | 저장소 전체 구조·설정·Notebook·데이터·PDF를 검사하는 자동 평가기 추가 | `--full`: 28 PASS, 0 WARN, 0 FAIL; raw schema, scanner/post-scan·SENS·REPORT 구조, native-unit, explanation unit contract, v9 N-1 적분, 4개 cache·11개 downstream CSV, 가명화 한계 대시보드, provenance, 원본 CSV SHA 및 raw-data-free CI 계약 포함; `evaluation/baseline-2026-07-14.json` |
| HYGIENE-001 | P1 | DONE | Finder/iCloud 숫자 접미사 충돌 복사본이 비공개 행 단위 파일의 ignore 규칙을 우회하지 못하게 차단 | 실제 `scored_15min_windows 2/3.csv` 등 충돌 복사본 발견; raw/row-level에 더해 EDA metadata/그림, 상세 그림, SENS 표·metadata·보고서, dashboard snapshot 변형을 경로 제한 ignore와 evaluator probe로 차단; 전체 평가 PASS |
| TEST-001 | P2 | DONE | 작은 합성 RTU fixture와 단위·회귀 테스트 추가 | raw schema 10개, scanner·post-scan·SENS·REPORT·fresh-clone·단위·시간축·EDA·전자책·다운로드·provenance 및 CI 보안 계약 5개를 포함해 Python 총 126개 통과 |
| ARCH-001 | P2 | DONE | 상세 Notebook의 전수 scan/cache 로직을 import 가능한 모듈/CLI로 추출 | `rtu_efficiency_scan.py`의 typed config/path/result API와 `python3 -m rtu_efficiency_scan`을 Notebook·CLI·합성 테스트가 공동 사용; v9 전수 scan/cache hit, Notebook 15개 코드 셀, scanner 회귀 8개 통과 |
| ARCH-002 | P2 | DONE | 상세 Notebook에 남은 cache→점수·요약·export 로직을 import 가능한 모듈/API로 추출 | `rtu_efficiency_analysis.py`의 frozen config/result·순수 계산·validation·11표 원자 export를 Notebook과 테스트가 공동 사용; 기존 11 CSV byte SHA와 7 figure SHA 전부 동일, 15개 코드 셀 PASS |
| ARCH-003 | P2 | DONE | 새 clone에서 Notebook 없이 scan→점수·검증→11표 export를 한 명령으로 실행하고 동시 downstream writer를 직렬화 | typed CLI가 원본 경로·설비명 없는 JSON 1건만 stdout에 쓰고 진단은 stderr로 분리; `.analysis.lock` `LOCK_EX`, stale metadata 제거, 11 CSV 원자 교체 후 metadata-last 재커밋과 실패 정리를 회귀 검증; 정식 cache hit에서 33,696,013행·187,213 window·187,200 valid window·11표 263,357행 |
| META-001 | P2 | DONE | EDA/효율 산출물 metadata에 생성 시각, Git SHA, 원본 SHA, 파라미터, 패키지 버전 기록 | EDA metadata v2, 상세 cache v9, downstream analysis metadata v1이 같은 raw SHA와 scan fingerprint를 이어받고 코드·설정·단위·환경, 4개 cache·11개 결과 byte/SHA/row를 결속하며 전체 평가에서 실제 파일과 대조 |
| PERF-001 | P2 | DONE | 모든 이상 원시행을 메모리에 누적하지 않고 제한·스트리밍 저장 | `StreamingAnomalyCsvSink`가 source-order head 최대 100,000행을 temp append→fsync→원자 교체; 정식 64,963 matched/cached, drop 0, peak buffer 6,104; all-anomaly cap·0행·실패 rollback 합성 테스트, v9 전수 scan/cache hit 및 4개 CSV 행 수·byte·SHA 전체 평가 통과 |
| EDA-001 | P2 | DONE | 표본의 마지막 청크 과대표집과 시간별 전류 평균의 청크 비가중 오류 수정 | `splitmix64_priority_v1` 전역 위치 표본을 170,000행으로 제한하고 청크 경계 불변성 및 행 수 가중 시간별 전류 평균을 합성 회귀 4개·metadata/evaluator 계약·33,696,013행 정식 재생성으로 검증 |
| DOWNLOAD-001 | P2 | DONE | 기존 CSV도 ZIP 항목 크기/해시 또는 데이터 계약으로 검증 | committed CSV SHA `3b4e1ff2...d0dce5`; 실제 1.5 GB ZIP·4.9 GB 기존 CSV 검증 PASS; 신규 파일 임시 추출→검증→원자 이동, 기존 손상 파일 보존·실패를 합성 회귀 6개로 검증 |
| DATA-002 | P2 | DONE | 입력 CSV의 컬럼 순서·dtype·허용 열 집합이 바뀌면 전체 scan 전에 명시적으로 차단하는 schema drift 계약 추가 | schema v1 fingerprint `bfbae04a...c61c0`; 정확한 ordered 19열·선두 4,096행 preflight와 전 청크 wide parse 검증을 EDA/scanner/downloader/Notebook에 공용 적용, overflow·nullable·calendar·late extra-field 포함 10개 schema 및 최신 전체 105개 회귀 PASS; 실제 33,696,013행 양쪽 전수 scan과 cache parity 재검증 |
| PRIV-001 | P2 | DONE | 추적 Notebook 출력에서 원시 5초 계측행을 제거·마스킹 | 두 추적 Notebook 모두 저장 output 0개; 평가기에서 0/2 및 0/15 확인 |
| BOOK-001 | P2 | DONE | 전자책 그림 중복, 참고문헌 링크/번호, 노출된 LaTeX 명령 수정 | 본문 그림 7개를 각 1회, 외부 링크/번호 12개, raw LaTeX 0건; PDF 링크 annotation 12개 |
| SENS-001 | P2 | DONE | 라벨 없이도 임계값·점수 가중치 변화에 대한 설비/구간 순위 안정성, top-k overlap, 순위 범위를 재현 가능하게 평가 | 원시 PF·전압 임계값은 고정하고 canonical 주변의 bounded `0.75×/1.25×` OAT 16개+baseline+equal-weight 구조 stress와 decision quantile 3쌍을 187,200 window에서 평가; fingerprint `f72d07e5...b3d2f`, 국소 최소 Spearman 0.9930/top-50 Jaccard 0.5873, 전체 설비 최대 rank range 6; 4표·보고서·설정·provenance integrity SHA, stale-writer/metadata-last, 13개 SENS·105개 전체 회귀, `--full` 26 PASS; `EQ-##` 역연결·공개 미승인과 label-free 한계 명시 |
| REPORT-001 | P2 | DONE | 월별·설비별 상대 진단지표 변화 감지와 자동 보고서 생성 | metadata-bound 일별 valid-window 1,950행·월별 all-window 65행만 읽어 65개 월 진단·260개 상대 변화·13개 최신 검토행 생성; fingerprint `34026fb5...f4f4`, 4 artifact SHA 결정성, 수식·scope·coverage·privacy·변조·stale source·SH→EX·metadata-last 8개 회귀와 독립 evaluator 통과; 최신 2025-04 provisional, review/priority 0개; 실제 숫자는 전체 Git 제외 |
| CI-001 | P2 | BLOCKED | 원본 데이터 없이 실행되는 정적 검사·합성 fixture 테스트 CI 추가 | 로컬 workflow는 불변 SHA의 checkout v4.3.0/setup-python v5.6.0/setup-node v4.4.0, credential 비보존, `pip check`, Python 126개, dashboard no-write→type/lint/build·4개·npm audit, ebook `--verify`, 빠른 평가와 PUBLIC fail gate를 모두 통과; `.github/`가 아직 untracked이고 실제 원격 run은 PRIVATE 전환·push 승인 필요 |
| DOCS-001 | P2 | DONE | 현재 공개·Release·라이선스 상태와 재현·검증 인계 문서를 실제 상태에 맞춤 | README/DATASET/Release 초안에 현재 PUBLIC·Release 미게시를 명시하고 새 clone 다운로드 불가를 고지; ZIP+CSV verifier, `npm ci`·no-write 우선 dashboard 순서, fast/full/dashboard/ebook 합격 명령, 전자책 라이선스 미결정 범위 문서화 |
| PUBLISH-001 | P2 | DONE | 승인된 agent 브랜치에 안전한 변경을 push하고 검토 가능한 draft PR 생성 | 2026-07-14 사용자 공개 승인 후 commit `9bb1d10`의 107개 변경 파일을 `agent/rtu-audit-20260714`에 push; draft PR #1 생성; raw CSV/ZIP·private sensitivity/dashboard snapshot은 제외하고 `main`은 변경하지 않음 |
| UX-001 | P3 | DONE | 설비·기간·임계값을 탐색하는 읽기 전용 대시보드 | 여섯 요약 CSV를 metadata 행·byte·SHA와 대조해 843,280-byte JSON(SHA `32f36f3b...b283`)으로 변환; `EQ-01`~`EQ-13` 출력 내부 가명만 표시하되 저장소 동반 요약으로 재연결 가능하고 공개 미승인임을 UI에 명시; stale snapshot을 덮어쓰기 전에 차단, 4개 회귀·build·lint·typecheck·HTTP 200·npm 취약점 0·전체 평가 PASS |
| EBOOK-002 | P3 | DONE | 전자책 TOC 쪽수·수식 조판의 추가 편집 품질 개선 | 70개 목차 링크의 자리표시자→PDFKit 목적지→실제 쪽수→최종 목적지 안정성 2단계 검증; 표시 수식 24개 native MathML·수식형 text block 71개 조판, raw LaTeX 0; PDF SHA `41998cc2...659`, raster `1de346cf...794e`, fingerprint `ccf038ae...9177`; 121쪽·7 contact sheet와 주요 27쪽 원본 시각 승인 PASS |
| MODEL-001 | P3 | BLOCKED | 현장 라벨 확보 후 시계열 검증 기반 이상 탐지/예지 모델 평가 | 누수 없는 시계열 분할과 정답 라벨 필요 |
| SUPPLY-001 | P3 | BLOCKED | Python 전이 의존성과 wheel hash를 Ubuntu x64/Python 3.13 기준으로 완전 잠금 | `pip lock`은 현재 Python·플랫폼에만 유효하므로 Linux resolver 또는 CI 실행과 지원 플랫폼 정책이 필요 |

## 전체 감사 핵심 발견

### P0

- 문서의 “비공개 저장소” 설명과 달리 원격은 `PUBLIC`이다. 원본 CSV/ZIP은 Git에 없고 Release도 없지만, 설비명·기간·요약 계측 결과·그림·전자책은 공개 상태다.

### P1

- `SEC-GATE-001`은 외부 상태를 바꾸지 않은 채 CI checkout credential을 비보존하고, write 권한·privileged event·secret context·원본 다운로드를 평가기에서 금지한다. workflow는 PUBLIC 가시성에서 마지막에 실패하며, `SEC-001`이 BLOCKED인 동안 SENS 결과와 dashboard snapshot을 stage하면 로컬 평가도 실패한다. 비밀 패턴 검사는 생성 HTML까지 포함한다.
- 상세 분석 캐시가 임계값, feature 코드, 표본 설정, 원본 SHA, 환경 버전을 지문에 넣지 않던 문제는 `REPRO-001`에서 현재 v9 fingerprint와 회귀 테스트로 수정했다. `META-001`은 여기에 코드 파일 해시, 생성 시각, Git 상태와 패키지 버전, 4개 CSV 산출물의 byte/SHA/row를 양쪽 분석 산출물에 결속했다.
- 고정 W/Wh/kWh 가정은 `SCI-001`에서 제거했다. 기본 산출물은 native 변화량/native-unit-hours이며, 현장 단위를 명시적으로 확인한 구성에서만 SI 변환과 계수기-적분 수치 검증을 수행한다.
- 13개 설비의 2025-03-09 rollback은 `DATA-001`에서 `localtime` 달력축, timestamp 품질 필드, silent dedup 금지 계약으로 문서화했고 생성기·회귀 테스트에 결속했다.
- `operation`은 전 행에서 1이고 생산량·고장/정비 라벨이 없다. 현재 위험 순위는 계산 일관성까지는 평가할 수 있지만 실제 효율저하 탐지 정확도는 평가할 수 없다.
- 기초 EDA Notebook은 `REPRO-002`에서 첫 코드 셀이 필수 산출물을 먼저 생성하도록 수정했고, `--skip-notebook`으로 실행 중 자기 덮어쓰기를 막는다.
- 전자책 원고→PDF→QA 해시 단절은 `EBOOK-001`에서 schema v2 단일 명령 빌드, 실패 롤백, 동시 실행 잠금과 시각 승인 결속으로 수정했다.
- 프로젝트 코드·데이터·전자책 라이선스와 재배포 범위가 결정되지 않았다.

### P2/P3

- 상세 Notebook의 N-1 적분·청크 경계·gap·rollback·빈 이상치 오류는 `rtu_efficiency.py`와 합성 회귀로 수정했다. `ARCH-001`에서는 전수 scan/cache 경계를 import-safe `rtu_efficiency_scan.py`로 추출해 Notebook과 독립 CLI가 동일한 typed config/path/result API를 사용한다. `ARCH-002`에서는 cache 이후의 요약·run·robust 점수·episode·추세·검증·11표 export를 `rtu_efficiency_analysis.py`로 옮겨 Notebook을 표현 계층으로 제한했다. `ARCH-003`에서는 같은 모듈의 typed CLI가 scan부터 검증·export까지 한 명령으로 수행하고, stdout의 단일 원본 경로·설비명 없는 JSON과 stderr 진단을 분리하며, `.analysis.lock`의 배타 잠금 안에서 stale metadata를 제거한 뒤 11 CSV를 원자 교체하고 metadata를 마지막에 기록한다. 이상 원시행은 청크당 작업 메모리와 고정 100,000행 상한 안에서 원자적으로 저장하고, 전체 일치·보존·제외 수를 분리 기록한다. 상한 초과 시 run 상세는 보존된 source-order head 범위임을 표시하지만 월별 노출률은 전수 window 카운터로 정확히 유지한다.
- EDA 표본·시간별 전류 집계 오류는 `EDA-001`에서 수정했다. 전역 위치 기반 `splitmix64_priority_v1` 표본은 170,000행으로 제한되고 청크 경계에 불변하며, 정식 재생성에서 시간별 46,813개 키와 행 수·전력 합계·전력 평균은 유지한 채 청크 경계별 1개씩 정확히 33개 시간별 전류 행을 보정했다. R/S/T상 최대 절대 변화는 각각 3.07602/2.14872/2.36609이고, 이전·신규 표본은 모두 170,000행이며 exact-row hash가 812행 겹쳤다.
- `DATA-002`의 wide/lossless reader는 `timestamp`·`localtime`·`operation`을 문자열로 먼저 보존하고, 명시적 결측·정수 범위·달력 검증 뒤 consumer dtype으로 정규화하므로 조기 coercion이나 wraparound를 허용하지 않는다.
- 기간 전체 유효전력 시간누적은 `localtime`이 정확히 5초 증가한 N-1 인접 쌍에서 앞 시점의 값만 사용한다. 정식 v9 재생성에서 33,696,000개 구간이 유효했고 gap·비증가·파싱 실패로 제외된 구간은 0개였다.
- 전자책 그림 중복·참고문헌 번호/URL·노출 LaTeX 문제는 `BOOK-001`에서 수정했고 HTML/PDF 링크와 전 페이지 raster로 회귀 검사한다.
- 기존 다운로드 스크립트의 CSV 무검증 문제는 `DOWNLOAD-001`에서 수정했다. 검증된 ZIP의 단일 항목 크기와 committed raw CSV SHA를 대조하고, 신규 추출은 임시 파일 검증 후 원자 이동하며, 기존 손상 파일은 자동 덮어쓰기하지 않는다.
- 추적 Notebook의 저장 출력은 `PRIV-001`에서 모두 제거했으며, 재현은 코드와 생성 CSV로 검증한다.
- `SENS-001`은 canonical 8개 post-scan 성분에 bounded `0.75×/1.25×` OAT와 별도 equal-weight stress를 적용하고, watch/high quantile의 선택 집합 변화를 라벨 없는 순위 안정성으로만 평가한다. 4표·보고서·설정·provenance의 result integrity SHA를 export 직전에 재검산하고, analysis SH→sensitivity EX 잠금 순서와 metadata-last commit으로 stale/변조 결과를 차단한다.
- `REPORT-001`은 원본·행 단위·scored-window를 읽지 않고 metadata에 결속된 일별 valid-window와 월별 all-window 두 요약만 사용한다. 전력·PF·risk의 행 수 가중 월 집계와 all-window 노출 분모를 분리하고, 날짜·valid 행·all-window 행 coverage의 최솟값, 연속 월 변화, 기준월 MAD 기반 기술적 shift를 계산한다. 행 수 coverage는 누락과 중복이 상쇄되는 간격을 식별하지 못하는 proxy이며, 결과는 통계적 유의성·고장·효율 판정이 아니다.
- `UX-001`은 검증된 여섯 요약 CSV에서만 8 MiB 이하 스냅샷을 만들고 설비명을 결정적 별칭으로 치환한다. 대시보드는 기간·설비·위험도·저역률 노출 필터와 drill-down을 제공하지만 외부 전송·인증·저장·쓰기 기능은 두지 않았다. 결정적 `EQ-##`는 출력 내부 가명일 뿐 저장소 동반 요약과 재연결 가능하며 공개 릴리스·배포 승인을 받지 않았다.
- `EBOOK-002`는 목차 70개의 실제 쪽수와 내부 이동 대상을 자리표시자 PDF와 최종 PDF에서 각각 검증해 쪽수 삽입에 따른 재배치를 fail-closed 처리한다. 표시 수식 24개는 native MathML로 분수·첨자·합/적분 경계를 보존하고, 수식형 `text` 블록 71개는 별도 조판과 제어된 줄바꿈을 사용한다. 장 앞 구분선으로 생기던 고립 빈 페이지 가능성도 회귀로 차단했다.
- `DOCS-001`은 확인된 원격 `PUBLIC`·Release 미게시 상태를 README·DATASET·Release 초안에 현재형으로 기록해 존재하지 않는 다운로드 경로를 제공 중인 것처럼 보이던 문제를 바로잡았다. 수동 경로도 ZIP만 확인하지 않고 `verify_dataset.py`로 CSV SHA/schema까지 검증하며, dashboard는 stale snapshot을 덮어쓰기 전에 `check-data`를 먼저 실행한다.

### 검증된 강점

- ZIP SHA와 압축 해제 CSV SHA `3b4e1ff2...d0dce5`가 각각 committed checksum 및 양쪽 provenance와 일치하고, CSV는 33,696,013행·19열·13개 설비·결측 0이다.
- EDA 일/시간/모듈 합계, 187,213개 15분 window, 64,963개 이상행, 균형 표본, 상위 위험/초과 50개 등 35개 교차 검사가 모두 일치한다.
- 기본 상세 분석은 `unconfirmed/native` 단위 계약과 v9 N-1 적분·bounded anomaly cache로 33,696,013행을 다시 생성했고, SI 라벨 열이 없는 CSV, 33,696,000개 유효 구간, 설비별 2,592,000개 구간, 이상행 64,963/64,963/0 및 cache hit를 검증했다.
- 기본 EDA와 상세 분석 metadata는 동일한 raw CSV SHA-256을 기록하며, 평가기가 현재 Git HEAD·코드 파일 해시·분석 파라미터·패키지 버전과 실제 4.9 GB CSV 해시를 교차검사한다.
- downstream `analysis_metadata.json`은 scan provenance/fingerprint와 네 cache CSV, post-scan 코드·설정·단위·Python/NumPy/pandas, 11개 결과 CSV의 행 수·byte·SHA-256을 연결한다. export는 배타 잠금 안에서 stale metadata를 먼저 제거하고 11개 CSV를 원자 교체한 뒤 metadata를 마지막 commit marker로 저장하며, 중간 실패 시 marker와 temp 파일을 남기지 않는다.
- 기본 EDA 보고서·Notebook·생성기에는 동일한 시간축/중복 키 계약이 포함되고, 새 clone bootstrap 테스트가 통과한다.
- 기본 EDA는 33,696,013행 정식 재생성과 metadata/evaluator 계약을 통과하며, 청크 경계에 무관한 제한 표본과 정확한 시간별 전류 평균을 사용한다.
- 원본·행 단위 대용량 산출물은 Git에서 제외되고, 소형 요약/그림만 추적된다. Finder/iCloud가 만든 숫자 접미사 충돌 복사본도 경로 제한 ignore와 evaluator가 차단한다.
- PR CI workflow는 원본 ZIP/CSV를 다운로드하지 않고 정적 검사·합성/산출물 회귀·빠른 평가만 수행하도록 평가기가 강제한다. 세 외부 Action은 불변 40자리 SHA로 고정하고 checkout credential을 보존하지 않으며, `pip check`, npm high-severity audit, dashboard type/lint/build/test, ebook manifest 검증을 포함한다. 현재 PUBLIC에서는 정책 gate가 최종 실패하므로 원격 성공 증거는 PRIVATE 전환과 push 승인 후에만 만들 수 있다.
- 민감도 분석은 187,200개 window와 18개 가중치·3개 decision 시나리오를 결속하며, 국소 최소 Spearman 0.9930에도 top-50 Jaccard가 0.5873까지 내려가 최상위 shortlist가 전체 순위보다 민감함을 확인했다. 이는 accuracy·false-positive rate·고장 확률·효율 검증이 아니다.
- 월별 변화 보고서는 13개 출력 내부 가명에 대해 5개월·4개 연속 월 비교를 재현하며, 65개 월 행과 260개 변화 행을 evaluator가 두 upstream 요약에서 독립 재계산한다. 실제 숫자 4개 artifact는 전체 Git 제외이고, `EQ-##`의 저장소 문맥 재연결 가능성과 공개 미승인을 metadata·보고서에서 강제한다.
- 로컬 대시보드는 13개 설비를 `EQ-01`~`EQ-13`으로만 표시하며, 2,720개 요약행의 여섯 원본 hash와 분석 fingerprint를 스냅샷에 결속한다. build의 자동 재생성이 stale/오염 snapshot을 가리는 문제는 canonical bytes를 수정 없이 먼저 비교하는 `check-data`와 변조 회귀로 차단했다. 깨끗한 `npm ci` 후 build·lint·typecheck·4개 테스트와 의존성 취약점 0건을 재검증했다. 단, 별칭은 저장소 문맥에서 재연결 가능하므로 익명화 또는 공개 안전을 의미하지 않는다.
- 전자책 PDF 크기·SHA·121쪽, 쪽수가 표시된 내부 목차 링크 70개, native MathML 24개, 7개 그림, 외부 링크 12개, 글리프·빈 페이지·가장자리·overflow, contact sheet 7개의 자동/시각 증거가 schema v2 manifest와 일치한다.

## 추가로 해볼 수 있는 작업

1. `DONE` 공개 범위 결정 전 fail-closed CI·staging·credential·secret gate (`SEC-GATE-001`)
2. `DONE` 데이터 계약과 schema drift 자동 차단 (`DATA-002`)
3. `DONE` 임계값·가중치 민감도와 순위 안정성 분석 (`SENS-001`); 라벨 전에는 false-positive가 아니라 순위 안정성만 평가
4. `DONE` 월별·설비별 상대 진단지표 변화 감지와 자동 보고서 (`REPORT-001`); 실제 숫자 산출물은 공개 범위 결정 전 로컬·Git 제외
5. `DONE` 전자책 TOC 쪽수·수식 조판의 추가 편집 품질 개선 (`EBOOK-002`)
6. `DONE` 실제 원격·Release·라이선스 상태와 합격 명령 문서화 (`DOCS-001`)
7. `BLOCKED` 원격 CI 활성화·검증 (`CI-001`): PRIVATE 전환과 push 승인 필요
8. `BLOCKED` 시간대/DST 또는 계측기 시각 보정값 확정: 현장 시계 정의 필요
9. `BLOCKED` 전력 불평형·역률 정의 교차검증: 계측기 사양 필요
10. `BLOCKED` 생산량 연계 KPI: 생산량·처리량 필요
11. `BLOCKED` 정비 기록 연계 precision/recall 및 lead-time: 정답 라벨 필요
12. `BLOCKED` 공개용 익명화·합성 샘플 패키지: 공개 범위와 라이선스 결정 필요
13. `DONE` 요약 데이터 기반 대시보드와 점검 후보 drill-down (`UX-001`)
14. `BLOCKED` Python 전이 의존성·wheel hash의 cross-platform 완전 잠금 (`SUPPLY-001`): 현재 직접 의존성만 선언되어 있어 전용 Ubuntu resolver/갱신 절차 설계 필요

## GOAL 완료 조건 최종 감사

최종 로컬 증거 기준: 2026-07-14, `python3 -W error::ResourceWarning -m unittest discover -s tests -q` 127/127, `python3 scripts/evaluate_project.py --full --json-out evaluation/baseline-2026-07-14.json` 28 PASS/0 WARN/0 FAIL. 전체 목표 판정은 `BLOCKED`이며 외부 결정이 필요한 조건 2·5·7이 남아 있다.

| # | 완료 조건 | 판정 | 증거·남은 이유 |
|---:|---|---|---|
| 1 | 추적 파일과 중요한 로컬 산출물 분류·감사 | PROVEN | 141개 non-ignored 파일 inventory, raw CSV/ZIP·row-level·민감도·dashboard snapshot ignore 정책, `PROJECT_AUDIT.md` 작업표·추가 작업 목록·평가 이력 |
| 2 | P0 해결 및 P1 상태·결정 이유 기록 | NOT PROVEN | `SEC-001` P0가 원격 `PUBLIC` 상태로 BLOCKED; PRIVATE 전환 또는 공개용 재설계 결정 필요 |
| 3 | 전체 평가 성공 | PROVEN | `--full` exit 0, 28 PASS·0 WARN·0 FAIL; ZIP/CSV SHA·schema·33,696,013행까지 검증 |
| 4 | 원본·코드·파라미터·환경·캐시·결과 provenance 검증 | PROVEN | EDA/detail metadata의 raw SHA·코드 해시·파라미터·환경·cache/result byte/SHA 결속과 full evaluator 교차검사 |
| 5 | 새 clone에서 문서 순서로 핵심 분석 재현 | NOT PROVEN | 안전한 107개 파일은 `agent/rtu-audit-20260714` 및 draft PR #1에 올라갔지만 `dataset-v1.0` Release가 없고 raw CSV/ZIP은 Git 제외되어 실제 핵심 분석을 fresh clone에서 실행할 수 없음 |
| 6 | 단위·시간대·임계값·이상 점수 한계가 코드·문서와 일치 | PROVEN | `SCI-001` native/unconfirmed 계약, `DATA-001` localtime/rollback 계약, `check_analysis_semantics`, `check_explanation_unit_contract`, 단위·시간·분석 회귀 통과 |
| 7 | 코드·데이터·전자책 공개 범위·라이선스 결정 | NOT PROVEN | README/DATASET/Release 초안이 code/data/ebook 권리·공개 범위를 미결정으로 표시; `LEGAL-001` 및 `SEC-001` 사용자·권리자 결정 필요 |
| 8 | 구현 항목별 검증 명령·결과·남은 위험 갱신 | PROVEN | 우선순위 작업표, 핵심 발견·강점, 추가 작업 목록, 평가 이력, 본 최종 감사표가 최신 테스트·평가·BLOCKED 이유를 기록 |

## 평가 이력

| 시각 | 대상 | 명령/검사 | 결과 | 비고 |
|---|---|---|---|---|
| 2026-07-14 | 데이터 ZIP | `bash scripts/download_dataset.sh` | PASS | SHA-256 `0141f850...42d8` |
| 2026-07-14 | 코드·Notebook | JSON parse, Python compile, `bash -n` | PASS | 저장된 Notebook error 없음 |
| 2026-07-14 | Git | `git fsck --full` | PASS | 추적 원본/ZIP 없음 |
| 2026-07-14 | 원격 보안 | `gh repo view ...` | FAIL | 문서와 달리 `PUBLIC`; SEC-001 생성 |
| 2026-07-14 | 데이터 배포 | `gh release view dataset-v1.0 ...` | FAIL | Release 없음; DIST-001 생성 |
| 2026-07-14 | 전체 로컬 평가 | `python3 scripts/evaluate_project.py --full --json-out evaluation/baseline-2026-07-14.json` | PASS | 당시 기준 16 PASS, 0 WARN, 0 FAIL; 3,369만 행 실제 검사 |
| 2026-07-14 | 회귀 테스트 | `python3 -m unittest discover -s tests -v` | PASS | 캐시·fresh-clone·단위·시간축·전자책 총 21개 테스트(EDA 수정 전) |
| 2026-07-14 | 상세 분석 v5 전수 재생성 | Notebook 코드 셀 2→24 순차 실행 | PASS | native/unconfirmed 모드, 33,696,013행, 스캔 76.3초, 전체 90.0초, `validation: PASS` |
| 2026-07-14 | 캐시 v5 재사용 | 설정→스캔 셀 재실행 후 `data_source == "cache"` | PASS | fingerprint `ffa499cf...ded4ba` |
| 2026-07-14 | 기본 EDA 재현성 | 생성기/Markdown/Notebook 동기화 및 빈 output temp bootstrap | PASS | 필수 CSV 선생성, 실행 중 Notebook 비덮어쓰기 |
| 2026-07-14 | 시간축 계약 | committed full-scan summaries 및 report generator 검사 | PASS | 13 rollback, 중복 키 9,360개/참여행 18,720개 |
| 2026-07-14 | 전자책 schema v2 최초 빌드 | `python3 sources/build_ebook.py --build-date 2026-07-14` | PASS | 118쪽, PDF SHA `cb00383d...ca454`, raster `0cf91027...7519`, input fingerprint `da25746b...56b2` |
| 2026-07-14 | 전자책 schema v2 최초 자동·시각 QA | 전 페이지 PDFKit 렌더, QA v2, 6개 contact sheet 및 대표 페이지 원본 해상도 확인 | PASS | 그림 7, 외부 링크 12, 빈/edge/overflow/glyph/link 오류 0; visual review 결속 |
| 2026-07-14 | 기본 EDA 청크 경계 수정·정식 재생성 | `python3 rtu_eda.py` 및 이전/신규 산출물 비교 | PASS | 33,696,013행; 46,813개 시간별 키·행 수·전력 합계/평균 유지, 전류 33행 보정; R/S/T상 최대 절대 변화 3.07602/2.14872/2.36609; 170,000행 표본 간 exact-row hash 812행 겹침 |
| 2026-07-14 | EDA 포함 회귀 테스트 | `python3 -m unittest discover -s tests -v` | PASS | 캐시 2, fresh-clone 4, 단위 4, 시간축 5, 전자책 6, EDA 집계 4로 총 25개 |
| 2026-07-14 | EDA 수정 후 전체 로컬 평가 | `python3 scripts/evaluate_project.py --full --json-out evaluation/baseline-2026-07-14.json` | PASS | 95개 non-ignored 파일, 17 PASS, 0 WARN, 0 FAIL; 33,696,013행 실제 검사 및 EDA metadata/evaluator 계약 통과 |
| 2026-07-14 | 상세 분석 v6 N-1 전수 재생성 | Notebook 코드 셀 2→24 순차 실행 | PASS | 33,696,013행, 스캔 107.3초, 유효/제외 구간 33,696,000/0, `validation: PASS`; fingerprint `6966fa51...6d4` cache hit 재검증 |
| 2026-07-14 | 상세 적분·빈 이상치 포함 회귀 테스트 | `python3 -m unittest discover -s tests -v` | PASS | 캐시 2, fresh-clone 4, 단위 4, 시간축 5, 전자책 6, EDA 집계 4, 상세 적분·빈 이상치 10으로 총 35개 |
| 2026-07-14 | v6 설명 동기화 전자책 재빌드·시각 QA | `python3 sources/build_ebook.py --build-date 2026-07-14` 및 `--verify` | PASS | 118쪽, PDF SHA `166a756e...902`, raster `9926f3dd...ce4`, input fingerprint `d9de95d3...c9c`; contact sheet 6개와 51–54·108쪽 원본 해상도 확인 |
| 2026-07-14 | v6 교정 후 전체 로컬 평가 | `python3 scripts/evaluate_project.py --full --json-out evaluation/baseline-2026-07-14.json` | PASS | 97개 non-ignored 파일, 17 PASS, 0 WARN, 0 FAIL; 33,696,013행, v6 N-1 적분, 최신 전자책 시각 승인까지 검사 |
| 2026-07-14 | 기본 EDA provenance v2 정식 재생성 | `python3 rtu_eda.py --skip-notebook` | PASS | 33,696,013행·170,000 표본·13설비 유지; raw SHA `3b4e1ff2...d0dce5`, code SHA `d0da076a...f6b49`, Git/UTC/파라미터/Python·4개 패키지 결속 |
| 2026-07-14 | 상세 분석 v7 provenance 전수 재생성·cache hit | Notebook 코드 셀 2·5·6 순차 실행 및 재실행 | PASS | 스캔 103.8초, fingerprint `b140973b...34f3`, raw SHA `3b4e1ff2...d0dce5`, code SHA `31ea57d8...0634`; 33,696,000/0 구간 유지 |
| 2026-07-14 | provenance 포함 회귀 테스트 | `python3 -m unittest discover -s tests -v` | PASS | 캐시 2, fresh-clone 4, 단위 4, 시간축 5, 전자책 6, EDA 집계 4, 상세 분석 11, provenance 6으로 총 42개 |
| 2026-07-14 | META-001 후 전체 로컬 평가 | `python3 scripts/evaluate_project.py --full --json-out evaluation/baseline-2026-07-14.json` | PASS | 99개 non-ignored 파일, 18 PASS, 0 WARN, 0 FAIL; 실제 raw CSV SHA, 양쪽 provenance, v7 N-1 적분, 최신 전자책 시각 승인까지 검사 |
| 2026-07-14 | 실제 ZIP·기존 CSV 다운로드 경로 검증 | `bash scripts/download_dataset.sh` | PASS | ZIP SHA `0141f850...42d8`, CSV SHA `3b4e1ff2...d0dce5`; 기존 4.9 GB CSV를 다시 해시 검증 |
| 2026-07-14 | DOWNLOAD-001 포함 회귀 테스트 | `python3 -m unittest discover -s tests -v` | PASS | 기존/신규/손상/부분추출/중복 ZIP 항목 회귀 6개 추가, 총 48개 |
| 2026-07-14 | DOWNLOAD-001 후 전체 로컬 평가 | `python3 scripts/evaluate_project.py --full --json-out evaluation/baseline-2026-07-14.json` | PASS | 102개 non-ignored 파일, 18 PASS, 0 WARN, 0 FAIL; ZIP·CSV checksum 계약과 실제 raw CSV SHA까지 검사 |
| 2026-07-14 | raw-data-free CI 로컬 동등 검증 | workflow YAML parse, Python/shell 구문, 48개 회귀, `python3 scripts/evaluate_project.py` | PASS | 원본 다운로드/`--full` 없음, 최소 `contents: read`; 빠른 평가 18 PASS, 1 expected WARN, 0 FAIL |
| 2026-07-14 | 최신 전체 로컬 평가 | `python3 scripts/evaluate_project.py --full --json-out evaluation/baseline-2026-07-14.json` | PASS | 103개 non-ignored 파일, 19 PASS, 0 WARN, 0 FAIL; CI 계약과 실제 raw CSV SHA까지 검사 |
| 2026-07-14 | 상세 분석 v8 bounded anomaly 전수 재생성·cache hit | Notebook 코드 셀 2·5·6 순차 실행, 재실행 및 전체 코드 셀 실행 | PASS | 스캔 106.2초, fingerprint `30500228...1b88d`; 33,696,013행, N-1 33,696,000/0, 이상행 matched/cached/dropped 64,963/64,963/0, peak buffer 6,104, 57개 청크; cache hit 4.3초 |
| 2026-07-14 | bounded anomaly 포함 회귀 테스트 | `python3 -m unittest discover -s tests -v` | PASS | all-anomaly cap, zero-row schema, atomic rollback, truncated 월별 전수 집계를 포함해 총 59개 |
| 2026-07-14 | v8 설명 동기화 전자책 재빌드·시각 QA | `python3 sources/build_ebook.py --build-date 2026-07-14`, contact sheet 6개 전수 검토 및 visual approval | PASS | 118쪽, PDF SHA `9a89877e...a1b1`, raster SHA `9c56a48d...5d82`, input fingerprint `0b9e4141...63fc`; 자동 실패 0, 전 페이지 시각 승인 PASS |
| 2026-07-14 | PERF-001 후 최신 전체 로컬 평가 | `python3 scripts/evaluate_project.py --full --json-out evaluation/baseline-2026-07-14.json` | PASS | 104개 non-ignored 파일, 20 PASS, 0 WARN, 0 FAIL; ignored anomaly CSV header·64,963행·byte·SHA, v8 provenance, 실제 raw CSV까지 대조 |
| 2026-07-14 | ARCH-001 공통 scanner/CLI 회귀 | `python3 -m unittest discover -s tests -v` | PASS | import side effect, typed path/config, scan/cache, N-1, rollback, 설정·손상 cache miss, chunk 불변성, bounded anomaly, CLI/API parity 포함 총 67개 |
| 2026-07-14 | 상세 분석 v9 공통 CLI 전수 재생성·cache hit | `python3 -m rtu_efficiency_scan --data-path rtu_data_full.csv --output-dir rtu_efficiency_outputs --force-rescan` 및 동일 설정 재실행 | PASS | 스캔 111.5초, cache hit 3.49초, fingerprint `1d2ef1fe...40b64`; 33,696,013행, N-1 33,696,000/0, 이상행 64,963/64,963/0, peak buffer 6,104, 57개 청크; 4개 CSV byte/SHA/row 결속 |
| 2026-07-14 | ARCH-001 Notebook 공용 API 실행 | `TerminalInteractiveShell`로 15개 코드 셀 순차 실행 | PASS | `data_source == "cache"`, scanner 결과→요약·그림·export 전 경로, 최종 `validation: PASS`; 저장 output 0/15 유지 |
| 2026-07-14 | v9 설명 동기화 전자책 재빌드·시각 QA | `python3 sources/build_ebook.py --build-date 2026-07-14`, contact sheet 6개 전수 검토, `--approve-visual-review`, `--verify` | PASS | 118쪽, PDF SHA `0227d956...fe0d4`, raster SHA `7fc07668...9686`, input fingerprint `16c9a3c7...6d85c`; 자동 실패 0, 1–118쪽 전 페이지 시각 승인 PASS |
| 2026-07-14 | ARCH-001 후 최신 전체 로컬 평가 | `python3 scripts/evaluate_project.py --full --json-out evaluation/baseline-2026-07-14.json` | PASS | 106개 non-ignored 파일, 21 PASS, 0 WARN, 0 FAIL; v9 scanner 구조·provenance·4개 CSV 무결성, 최신 전자책 시각 승인, 실제 raw CSV까지 대조 |
| 2026-07-14 | ARCH-002 post-scan 모듈·회귀 | `python3 -m unittest discover -s tests -v` | PASS | import-safe config/result/API, 1행·상수 robust 점수, native/confirmed 단위, zero/truncated anomaly, exact run/episode, 빈 추세, fail-closed validation, 원자 export 포함 총 77개 |
| 2026-07-14 | ARCH-002 full-cache parity·Notebook 실행 | 공통 post-scan API temp export 비교 및 `TerminalInteractiveShell` 15개 코드 셀 순차 실행 | PASS | 11개 CSV 행 수·byte SHA 전부 기존 결과와 동일, 7개 figure SHA 동일, `source=cache`, 최종 `validation: PASS`, 저장 output 0/15 |
| 2026-07-14 | ARCH-002 downstream provenance | `analysis_metadata.json` 생성 및 빠른 evaluator | PASS | scan fingerprint `1d2ef1fe...40b64`, 4개 cache artifact, 코드·설정·native 단위·UTC/Git/Python 3.13.7/NumPy 2.4.4/pandas 3.0.2, 11개 CSV row/byte/SHA 결속; 빠른 평가 22 PASS, 1 expected WARN, 0 FAIL |
| 2026-07-14 | ARCH-002 설명 동기화 전자책 재빌드·시각 QA | `python3 sources/build_ebook.py --build-date 2026-07-14`, contact sheet 6개 전수 검토, `--approve-visual-review`, `--verify` | PASS | 118쪽, PDF SHA `cc018fd1...19690`, raster SHA `e6e93f64...5e22d`, input fingerprint `17120d88...c1846`; 자동 실패 0, 1–118쪽 시각 승인 PASS |
| 2026-07-14 | ARCH-002 후 최신 전체 로컬 평가 | `python3 scripts/evaluate_project.py --full --json-out evaluation/baseline-2026-07-14.json` | PASS | 109개 non-ignored 파일, 23 PASS, 0 WARN, 0 FAIL; scanner/post-scan 구조, 4개 cache·11개 downstream artifact, 최신 전자책 시각 승인, 실제 33,696,013행·raw SHA까지 대조 |
| 2026-07-14 | ARCH-003 typed full-pipeline CLI 정식 cache 실행 | `python3 -m rtu_efficiency_analysis --data-path rtu_data_full.csv --output-dir rtu_efficiency_outputs` | PASS | cache hit, 33,696,013행, 187,213 window/187,200 valid window, 11표 총 263,357행, fingerprint `1d2ef1fe...40b64`; stdout 단일 privacy-safe JSON·stderr 진단 분리, 11개 CSV와 7개 figure SHA 유지 |
| 2026-07-14 | ARCH-003 CLI·writer 직렬화 회귀 | `python3 -m unittest tests.test_rtu_efficiency_analysis -v` 및 `python3 -m unittest discover -s tests -v` | PASS | 분석 모듈 13/13, 전체 80/80; CLI/API first-scan·cache parity, `.analysis.lock` `LOCK_EX`, stale metadata 제거, 11 CSV 원자 교체·metadata-last, 실패 시 marker/temp 정리 검증 |
| 2026-07-14 | ARCH-003 빠른 구조 평가 | `python3 scripts/evaluate_project.py` | PASS | 22 PASS, 1 expected WARN, 0 FAIL; 원본 없이 실행되는 구조·합성·산출물 계약 통과 |
| 2026-07-14 | ARCH-003 설명 동기화 전자책 재빌드·시각 QA | `python3 sources/build_ebook.py --build-date 2026-07-14`, contact sheet 6개 전수 검토, 88–91쪽 고해상도 확인, `--approve-visual-review`, `--verify` | PASS | 119쪽, PDF SHA `a4214b09...9932f`, raster SHA `e4ffaf1f...3d39`, input fingerprint `720fc862...4f3aa`; 자동 실패 0, 1–119쪽 시각 승인 PASS |
| 2026-07-14 | ARCH-003 후 최신 전체 로컬 평가 | `python3 scripts/evaluate_project.py --full --json-out evaluation/baseline-2026-07-14.json` | PASS | 109개 non-ignored 파일, 23 PASS, 0 WARN, 0 FAIL; typed full-pipeline CLI·배타 writer·11개 downstream artifact, 최신 119쪽 전자책 시각 승인, 실제 33,696,013행·raw SHA까지 대조 |
| 2026-07-14 | UX-001 비식별 스냅샷·UI 회귀 | `cd dashboard && npm ci && npm run check-data && npx tsc --noEmit && npm run lint && npm test` | PASS | clean install 취약점 0; no-write freshness와 stale 변조 실패·비수정 회귀; 843,280 bytes·SHA `4dc2948c...8a51`, 13 aliases, 여섯 source artifact 2,720행; type/lint/build와 dashboard 4/4 |
| 2026-07-14 | UX-001 로컬 HTTP 응답 | `curl -i http://localhost:3000/` 및 응답 marker 검사 | PASS | HTTP 200; 한국어 제목·진단 한계·`EQ-01`·`native`·read-only marker 확인, 외부 배포 없음 |
| 2026-07-14 | UX-001 후 최신 전체 로컬 평가 | `python3 scripts/evaluate_project.py --full --json-out evaluation/baseline-2026-07-14.json` | PASS | 127개 non-ignored 파일, 24 PASS, 0 WARN, 0 FAIL; 비식별 dashboard snapshot/UI/CI와 실제 33,696,013행·private cache·119쪽 전자책까지 대조 |
| 2026-07-14 | DATA-002 schema·전체 회귀 | `python3 -W error::ResourceWarning -m unittest discover -s tests -v` | PASS | ordered 19열, bounded 4,096행 preflight, int/float 범위·nullable·달력·청크 경계 late extra-field·privacy를 포함해 91/91; schema fingerprint `bfbae04a...c61c0` |
| 2026-07-14 | DATA-002 실제 데이터 전수 재생성·cache parity | `python3 rtu_eda.py --skip-notebook`, `python3 -m rtu_efficiency_analysis --data-path rtu_data_full.csv --output-dir rtu_efficiency_outputs --force-rescan` 및 cache 재실행 | PASS | EDA·상세 모두 33,696,013행 전 청크 검증; 상세 285.2초, scan-only cache 3.22초, fingerprint `7cd76395...b816`; EDA 11 CSV+6 figure 및 상세 15 CSV+7 figure의 재실행 SHA 차이 0 |
| 2026-07-14 | DATA-002 대시보드·전자책 동기화 | `cd dashboard && npm run sync-data && npm run check-data && npm test`, `python3 sources/build_ebook.py --build-date 2026-07-14`, `--approve-visual-review`, `--verify` | PASS | dashboard 843,280 bytes·SHA `c2e41f0e...792d`, 4/4; 전자책 121쪽, PDF SHA `500c4640...378a`, raster `a89c560a...dde6`, input fingerprint `c80cde1f...0021`, 7개 contact sheet 전수와 100–106쪽 원본 검토 승인 |
| 2026-07-14 | DATA-002 후 최신 전체 로컬 평가 | `python3 scripts/evaluate_project.py --full --json-out evaluation/baseline-2026-07-14.json` | PASS | 130개 non-ignored 파일, 25 PASS, 0 WARN, 0 FAIL; 실제 4.9 GB CSV·33,696,013행 schema, EDA·cache·downstream·dashboard·121쪽 전자책 시각 승인을 대조 |
| 2026-07-14 | SENS-001 합성·변조·동시성 회귀 | `python3 -W error::ResourceWarning -m unittest tests.test_rtu_sensitivity -v` 및 전체 discover | PASS | SENS 13/13, 전체 105/105; 정상 범위 Spearman·overlap count·중첩 provenance 변조 무커밋, stale analysis writer, metadata-last/rollback, 원문명·window 시각 직접 비노출과 역연결 caveat 검증 |
| 2026-07-14 | SENS-001 정식 이중 재생성 | `python3 -m rtu_sensitivity` 2회 및 5개 artifact SHA 비교 | PASS | 187,200 window, 18 weight/3 decision/13 aliases; fingerprint `f72d07e5...b3d2f`; 4 CSV SHA `e5790c81...72f0`/`85110c01...c392`/`8875571e...bc08`/`1adc0363...ed77`, 보고서 `bf4c6b3b...ae37` 두 실행 동일 |
| 2026-07-14 | 출력 내부 가명 대시보드·충돌 복사본 방어 | `npm ci`, `npm run check-data`, `npx tsc --noEmit`, `npm run lint`, `npm test`, Git ignore/evaluator 검사 | PASS | snapshot 843,280 bytes·SHA `32f36f3b...b283`, 4/4+build; `EQ-##` 재연결·공개 미승인 UI/문서 강제; `* 2/3.*` 충돌 복사본이 private ignore를 우회하지 못하도록 차단 |
| 2026-07-14 | SENS-001 후 최신 전체 로컬 평가 | `python3 scripts/evaluate_project.py --full --json-out evaluation/baseline-2026-07-14.json` | PASS | 138개 non-ignored 파일, 26 PASS, 0 WARN, 0 FAIL; 실제 4.9 GB CSV·33,696,013행, 11개 downstream, SENS 5 artifacts, 가명화 한계 dashboard, 121쪽 전자책까지 대조 |
| 2026-07-14 | REPORT-001 합성·privacy·원자성 회귀 | `python3 -W error::ResourceWarning -m unittest tests.test_rtu_change_report -v` 및 전체 discover | PASS | REPORT 8/8, 전체 113/113; 가중 수식·scope·coverage·연속 월·threshold, 직접 설비명 비노출, 결정성, 결과 변조·stale source, analysis SH→report EX, metadata-last·temp 정리, CLI/API parity 검증 |
| 2026-07-14 | REPORT-001 정식 로컬 생성·독립 재계산 | `python3 -W error::ResourceWarning -W error::FutureWarning -m rtu_change_report` 및 evaluator 원본 요약 재계산 | PASS | 일별 1,950행·월별 65행 → 월 진단 65·변화 260·최신 13행; fingerprint `34026fb5...f4f4`; CSV SHA `da5e88ae...348a`/`c68325ca...54b5`/`04e1bf0c...9cef`, 보고서 `26a3eb2c...6609`; 최신 provisional, review/priority 0 |
| 2026-07-14 | REPORT-001 후 최신 전체 로컬 평가 | `python3 scripts/evaluate_project.py --full --json-out evaluation/baseline-2026-07-14.json` | PASS | 140개 non-ignored 파일, 27 PASS, 0 WARN, 0 FAIL; 실제 4.9 GB CSV·33,696,013행, 11개 downstream, SENS 5 artifacts, ignored REPORT 4 artifacts, 가명화 한계 dashboard, 121쪽 전자책까지 대조 |
| 2026-07-14 | EBOOK-002 2단계 목차·수식 조판·자동/시각 QA | `python3 sources/build_ebook.py --build-date 2026-07-14`, 7개 contact sheet 및 주요 27쪽 원본 검토, `--approve-visual-review`, `--verify` | PASS | 121쪽, 내부 목차 링크 70·native MathML 24·수식형 블록 71·외부 링크 12; 빈/edge/overflow/glyph/link 실패 0; PDF `41998cc2...659`, raster `1de346cf...794e`, fingerprint `ccf038ae...9177` |
| 2026-07-14 | EBOOK-002 회귀·구문 검사 | `python3 -W error::ResourceWarning -m unittest discover -s tests -v`, Python compileall, Swift typecheck, `git diff --check`, ebook `--verify` | PASS | 전자책 14/14 포함 Python 전체 121/121; MathML·raw LaTeX·수식형 fence·고립 구분선·목차 쪽수/링크 변조 회귀 통과 |
| 2026-07-14 | EBOOK-002 후 최신 전체 로컬 평가 | `python3 scripts/evaluate_project.py --full --json-out evaluation/baseline-2026-07-14.json` | PASS | 140개 non-ignored 파일, 27 PASS, 0 WARN, 0 FAIL; 실제 4.9 GB CSV·33,696,013행부터 70개 번호 목차 링크·24개 MathML·121쪽 시각 승인까지 대조 |
| 2026-07-14 | 남은 외부 결정 상태 재확인 | `gh repo view --json visibility`, `gh release view dataset-v1.0` | BLOCKED | 원격은 여전히 `PUBLIC`, Release는 없음; visibility 변경·Release 업로드·push는 사용자 승인 전 수행하지 않음 |
| 2026-07-14 | SEC-GATE/CI/DOCS 잔여 gap 병렬 감사·보강 | workflow·evaluator·ignore·README/DATASET/dashboard/ebook 교차검사, `tests.test_project_evaluator` | PASS | checkout credential 비보존, write/privileged/secret/raw-download/PUBLIC/staging fail gate, HTML 포함 110개 text secret scan, 10개 생성물 충돌 경로 계열, 현재 PUBLIC·Release 없음·라이선스 미결정 사실 표시; 보안 회귀 5/5 |
| 2026-07-14 | CI 공급망·로컬 동등 검증 | Action 릴리스 SHA 확인, `pip check`, `npm audit --audit-level=high`, dashboard check/type/lint/test, ebook `--verify`, YAML parse, compileall, `git diff --check` | PASS | checkout v4.3.0/setup-python v5.6.0/setup-node v4.4.0 불변 SHA; Python dependency conflict 0, npm vulnerability 0, dashboard 4/4+build, ebook 121쪽 fingerprint `ccf038ae...9177` |
| 2026-07-14 | SEC-GATE/DOCS 후 전체 회귀·평가 | `python3 -W error::ResourceWarning -m unittest discover -s tests -q`, fast evaluator, `python3 scripts/evaluate_project.py --full --json-out evaluation/baseline-2026-07-14.json` | PASS | Python 126/126; fast 26 PASS·1 expected WARN·0 FAIL; 141개 non-ignored 파일, full 27 PASS·0 WARN·0 FAIL, 실제 4.9 GB CSV·33,696,013행부터 dashboard·전자책까지 대조 |
| 2026-07-14 | SCI-001 설명 스크립트 단위 드리프트 수정 | `python3 -m unittest tests.test_project_evaluator tests.test_rtu_units -v` | PASS | 사례 수치의 W/kW/Wh 단정을 native unit/native-unit-hours로 정정하고 SI 단위 재발 방지 회귀 추가 |
| 2026-07-14 | 최종 전체 회귀·평가 | `python3 -W error::ResourceWarning -m unittest discover -s tests -q`, `python3 scripts/evaluate_project.py --full --json-out evaluation/baseline-2026-07-14.json` | PASS | Python 127/127; full 28 PASS·0 WARN·0 FAIL; 141개 non-ignored 파일·실제 4.9 GB CSV·33,696,013행·dashboard·전자책 대조 |
| 2026-07-14 | 승인된 공개 branch 게시 | `git push -u origin agent/rtu-audit-20260714`, GitHub draft PR 생성 | PASS | commit `9bb1d10`, 107개 변경 파일, PR #1; raw CSV/ZIP·private sensitivity/dashboard snapshot 제외; `main` 미변경 |
