# RTU Power Efficiency Analysis

`rtu_data_full.csv`의 3,369만 건 RTU 계측값을 대상으로 데이터 품질, 전력 품질, 이상 노출, 설비별 상대 위험 구간을 분석한 프로젝트다. 실행 가능한 Jupyter Notebook, 요약 보고서, 결과 그림, 로컬 읽기 전용 대시보드, 121쪽 한국어 전자책을 함께 제공한다.

**처음 방문했다면** [핵심 관찰](#핵심-관찰)과 [기초 EDA 보고서](RTU_DATA_EDA_REPORT.md)를 원본 데이터 없이 볼 수 있다. 생산량이나 처리량을 측정하지 않았으므로 분석 결과는 현장 점검 후보를 정하는 데 사용한다. 실제 에너지 효율은 이 데이터만으로 확정할 수 없다.

> **분석을 다시 실행하려면** 사용 권한이 있는 `rtu_data_full.csv` 원본이 필요하다. 2026-12-26 기준 `dataset-v1.0` 릴리스는 게시되지 않았다. 저장소는 현재 공개 상태이며 운영 텔레메트리의 비공개 원칙과 관련해 `SEC-001` 결정이 남아 있다. 원본과 행 단위 산출물은 로컬에만 보관한다.

## 주요 자료

- [전력 효율 분석 Notebook](RTU_Power_Efficiency_Analysis.ipynb)
- [Notebook 해설 스크립트](RTU_Power_Efficiency_Analysis_Explanation_Script.md)
- [기초 EDA Notebook](RTU_DATA_EDA.ipynb)
- [기초 EDA 보고서](RTU_DATA_EDA_REPORT.md)
- [진단 점수 민감도·순위 안정성 보고서 생성 방법](#민감도-보고서-생성)
- [RTU 전력 데이터 분석 A to Z 전자책](ebook_archive/RTU_Energy_Analytics_A_to_Z/editions/RTU_Energy_Analytics_A_to_Z_KO_v1.0.pdf)
- [데이터 검증 방법과 스키마](DATASET.md)
- [로컬 읽기 전용 진단 대시보드](dashboard/README.md)

## 데이터 개요

| 항목 | 값 |
|---|---:|
| 행 | 33,696,013 |
| 열 | 19 |
| 설비 | 13개 |
| 로컬 기간 | 2024-12-01 00:00:00 ~ 2025-04-30 00:00:00 |
| 기본 간격 | 5초 |
| 원본 CSV | 4,909,245,995 bytes |
| 원본 ZIP 크기 | 1,546,475,080 bytes |

원본 ZIP은 Git 이력에서 제외한다. 비공개 배포 경로가 마련되기 전까지(`DIST-001`) `scripts/download_dataset.sh`는 로컬 CSV의 무결성 검사에 사용한다. 파일이 없으면 다운로드 단계에서 실패한다. 스크립트는 기존 CSV의 SHA-256을 확인하고 손상된 파일을 자동으로 덮어쓰지 않는다.

`rtu_schema.py`는 해시 계산과 전수 분석 전에 원본 CSV가 정확한 19개 컬럼 순서인지 확인하고, 선두 4,096행의 논리 타입·`localtime` 달력값을 비공개 값이 드러나지 않는 오류로 검사한다. 이 bounded preflight 이후에는 모든 원본 청크를 wide dtype으로 읽어 범위·유한성·필드 수·달력값을 다시 검증한 뒤에만 EDA와 상세 scanner의 분석 dtype으로 정규화한다. 따라서 선두 표본 검사를 파일 전체 타입 검증으로 과장하지 않으며, 정식 원본의 byte-level 동일성은 별도 SHA-256 계약이 보장한다.

자세한 무결성 검증 방법과 19개 컬럼 정의는 [DATASET.md](DATASET.md)를 참고한다.

## 빠른 시작

### 환경 준비

다음 단계까지는 원본 데이터가 필요 없다. 분석에 사용한 [Python 환경](#재현-환경)을 기준으로 저장소 최상위 폴더에 가상 환경을 만든다.

```bash
git clone https://github.com/hyscodebase/rtu-power-efficiency-analysis.git
cd rtu-power-efficiency-analysis

python3 -m venv .venv
source .venv/bin/activate
python3 -m pip install -r requirements.txt
```

### 원본 검증과 상세 분석

승인된 원본을 저장소 최상위 폴더에 `rtu_data_full.csv`로 배치한다. 아래 첫 명령에서 무결성 검사를 통과한 후에만 다음 명령을 실행한다.

```bash
bash scripts/download_dataset.sh
python3 -m rtu_efficiency_analysis \
  --data-path rtu_data_full.csv \
  --output-dir rtu_efficiency_outputs
python3 rtu_eda.py
```

Notebook을 열려면 같은 가상 환경에서 `jupyter lab`을 실행한다.

Notebook 없이 상세 분석 전체를 재현하는 기준 경로는 위 `python3 -m rtu_efficiency_analysis` 명령이다. 이 한 명령이 typed 원본 scan/cache를 만들거나 검증된 cache를 재사용하고, 점수·요약·추세 계산과 validation을 거쳐 11개 downstream CSV를 원자적으로 저장한다. 같은 출력 폴더를 쓰는 실행은 `.analysis.lock`으로 직렬화되며, 기존 `analysis_metadata.json`은 export 시작 전에 제거되고 모든 CSV가 성공한 뒤 마지막 commit marker로 다시 기록된다. 표준 출력에는 원본 경로나 설비명을 포함하지 않는 행·window·표 수와 fingerprint 중심의 직접 식별자 없는 JSON 요약 한 건만 남긴다.

### 민감도 보고서 생성

상세 분석을 마친 뒤 아래 명령으로 점수 가중치와 watch/high 기준에 따른 순위 변화를 확인한다. 생성된 `rtu_sensitivity_outputs/SENSITIVITY_REPORT.md`는 로컬에서 열어 검토한다.

```bash
python3 -m rtu_sensitivity
```

이 명령은 `analysis_metadata.json`과 ignored `scored_15min_windows.csv`의 행 수·byte·SHA를 공유 잠금 아래 먼저 대조한다. 원시 5초 PF·전압 임계값은 고정한 채 canonical 8개 점수 성분을 각각 `0.75×/1.25×`로 바꾸어 재정규화한 16개 국소 시나리오, baseline, equal-weight 구조 stress를 평가한다. 별도로 relaxed/canonical/strict watch/high quantile 3쌍의 선택 집합을 비교한다. 출력은 실제 설비명과 window 시각 없이 `EQ-01`~`EQ-13` 별칭, Spearman 순위상관, 정규화 순위 이동, top-50/top-1% Jaccard, 설비 순위 범위만 담고 `rtu_sensitivity_outputs/sensitivity_metadata.json`을 마지막 commit marker로 기록한다. 단, `EQ-##`는 출력 내부 가명이지 익명화가 아니다. 저장소의 companion 요약에는 원 설비명이 남아 있어 저장소 문맥에서 역연결할 수 있으므로 linkage-safe하지 않고 공개 배포용으로 승인되지 않았다. 이는 분석자가 정한 grid 안의 라벨 없는 순위 안정성 검사이며, quantile 변경은 중첩 선택 집합의 크기만 바꾼다. 정확도·오탐률·고장 확률·효율, 여러 가중치 동시 변화의 일반 강건성 또는 상관 성분의 독립성을 검증하지 않는다.

### 월별 변화 보고서

월별 상대 변화와 다음 점검 후보를 로컬에서 생성하려면 다음 명령을 실행한다.

```bash
python3 -m rtu_change_report
```

이 경로는 원본·행 단위·scored-window 파일을 다시 읽지 않고 `analysis_metadata.json`이 결속한 `daily_equipment_metrics.csv`와 `monthly_anomaly_exposure.csv` 두 요약만 사용한다. 일별 표의 valid-window 범위는 전력·PF·위험 분포에, 월별 all-window 표는 저역률·저전압 노출 분모에 각각 사용해 서로 다른 scope를 억지로 같게 만들지 않는다. 연속 월의 percent/percentage-point 변화와 기준월 MAD 기반의 기술적 robust shift를 사전 정의된 검토 규칙에 대조하며, 달력 날짜·일별 valid 행·월별 all-window 행 coverage 중 최솟값이 부족하면 비교에서 제외하고 최신 미완료 월은 provisional로 표시한다. 집계 행 수 기반 coverage는 누락 간격과 중복 행이 정확히 상쇄되는 경우까지 식별하지 못하므로 완전성 확정값이 아니라 screening proxy다.

실제 숫자 산출물은 `rtu_change_report_outputs/`에 metadata-last로 저장되며 폴더 전체가 Git에서 제외된다. `EQ-##`는 여기서도 출력 내부 가명일 뿐 저장소 문맥에서 원 설비명으로 재연결 가능하다. 따라서 이 보고서는 `SEC-001`과 공개·라이선스 범위가 해결되기 전까지 로컬 검토 전용이며 공개 릴리스·배포 대상이 아니다. 변화·robust shift·review 등급은 분석자 정의 screening 정보이지 통계적 유의성, 인과, accuracy, false-positive rate, 고장, 실제 에너지 효율 또는 규격 위반의 증거가 아니다.

### 로컬 대시보드

상세 분석 결과를 브라우저에서 탐색하려면 Node.js 22.13 이상에서 로컬 대시보드를 실행한다.

```bash
cd dashboard
npm ci
npm run dev
```

실행 전에 여섯 개 요약 CSV의 행 수·byte·SHA-256을 `analysis_metadata.json`과 대조한 뒤 8 MiB 이하의 출력 내부 가명화 스냅샷을 다시 만든다. 화면에는 `EQ-01`~`EQ-13` 별칭만 사용하며 원문 설비명, 절대경로, 5초 원시 계측행은 포함하지 않는다. 그러나 결정적 별칭과 저장소의 companion 요약을 대조하면 원 설비명과 연결할 수 있으므로 익명화·linkage-safe 산출물이 아니며 공개 배포하지 않는다. 외부 API·인증·브라우저 저장소·쓰기 기능이 없는 로컬 진단 화면이고, 단위는 현장 확인 전까지 `unconfirmed/native`다.

### 스캔과 캐시 점검

`rtu_efficiency_scan.py` CLI는 대용량 CSV를 메모리에 전체 적재하지 않고 네 scan/cache artifact까지만 만드는 저수준 경로다. scanner 단계만 점검하려면 다음 명령을 사용하며, 이 명령은 downstream 분석 11표를 생성하지 않는다.

```bash
python3 -m rtu_efficiency_scan \
  --data-path rtu_data_full.csv \
  --output-dir rtu_efficiency_outputs
```

`rtu_efficiency_analysis.py`는 검증된 scan 결과에서 점수·요약·추세를 계산하고 scan fingerprint·네 cache artifact·분석 코드/설정·단위·실행 환경·11개 결과 해시를 `analysis_metadata.json`에 결속한다. `RTU_Power_Efficiency_Analysis.ipynb`는 같은 두 API를 호출한 뒤 표와 그림만 표현한다. 원본과 scanner 코드·설정이 바뀌지 않으면 검증된 cache를 재사용하고, 원본부터 강제로 다시 읽으려면 두 CLI 중 실행할 명령에 `--force-rescan`을 추가한다.

## 핵심 관찰

- 13개 설비에 각각 2,592,001행이 존재하며 결측치는 발견되지 않았다.
- `timestamp` 역행 13회와 중복 초과 키 추정 9,360건이 있어 시간축 해석에 주의가 필요하다.
- 15번 예비건조기와 17번 6호기는 프로젝트 기준 저역률 노출 후보가 각각 약 1.0125%, 0.9904%다.
- 13번 3호기는 평균 상전압 저하 후보가 약 0.5034%, 심한 상전압 저하 후보가 약 0.3472%다.
- 첫 30일과 마지막 30일 비교에서는 선택한 지표의 뚜렷한 장기 열화를 확인하지 못했다.
- 상별 역률과 P/Q 기반 역률이 일치하지 않아 계측 정의와 생성 관계를 현장에서 교차검증해야 한다.
- 점수 성분의 국소 `0.75×/1.25×` 변화에서는 최저 window Spearman이 0.9930이지만 top-50 Jaccard는 0.5873까지 낮아진다. equal-weight 구조 stress에서는 Spearman 0.9142, top-50 Jaccard 0.1111이므로 전체 순위보다 최상위 shortlist가 가중 구조에 더 민감하다.

위 수치는 고장 판정이나 공식 규격 위반을 뜻하지 않는다. 프로젝트의 임계값과 복합 점수는 조사 우선순위용 가설이다.

## 저장소 구조

```text
.
├── RTU_Power_Efficiency_Analysis.ipynb
├── RTU_DATA_EDA.ipynb
├── rtu_eda.py
├── rtu_efficiency_scan.py
├── rtu_efficiency_analysis.py
├── rtu_sensitivity.py
├── rtu_change_report.py
├── rtu_efficiency.py
├── rtu_cache.py
├── rtu_provenance.py
├── rtu_schema.py
├── rtu_units.py
├── eda_outputs/
├── rtu_efficiency_outputs/
├── rtu_sensitivity_outputs/    # 상세 분석 후 로컬에서 생성
├── rtu_change_report_outputs/  # local-only, Git ignored
├── dashboard/
├── ebook_archive/
├── scripts/
├── tests/
├── .github/workflows/quality.yml
├── DATASET.md
└── requirements.txt
```

행 단위 결과와 100MiB를 넘는 집계 파일은 저장소에서 제외한다. 포함된 소형 요약 CSV와 그림은 Notebook 결과를 빠르게 검토하기 위한 산출물이다.

## 재현 환경

분석 검증 환경은 Python 3.13, NumPy 2.4.4, pandas 3.0.2, Matplotlib 3.10.8, seaborn 0.13.2다. 대시보드는 Node.js 22.13 이상과 잠금 파일 기반 `npm ci`를 사용한다. Python 직접 의존성 선언은 [requirements.txt](requirements.txt), 대시보드의 완전한 설치 잠금은 [dashboard/package-lock.json](dashboard/package-lock.json)에 있다. Python의 전이 의존성·wheel hash는 아직 완전 잠금되지 않았다는 한계가 있다.

## 검증

구문 검사와 합성 데이터 기반 테스트는 원본 없이 실행할 수 있다. 기본 평가에는 로컬 산출물을 대조하는 항목도 있다. 새로 복제한 저장소에는 `eda_outputs/hourly_summary.csv`와 민감도 보고서 등 일부 파일이 없어 관련 검사가 실패할 수 있다. 전체 데이터 검사를 생략했다는 경고와 산출물 검증 실패를 구분한다.

```bash
python3 -m compileall -q rtu_eda.py rtu_cache.py rtu_change_report.py rtu_efficiency.py rtu_efficiency_scan.py rtu_efficiency_analysis.py rtu_sensitivity.py rtu_provenance.py rtu_schema.py rtu_units.py scripts tests ebook_archive/RTU_Energy_Analytics_A_to_Z/sources ebook_archive/RTU_Energy_Analytics_A_to_Z/qa
python3 -m unittest discover -s tests -v
python3 scripts/evaluate_project.py
```

검증된 원본 CSV와 ignored 분석 산출물이 있는 로컬 환경에서는 실제 3,369만 행과 모든 provenance를 포함한 전체 평가를 실행한다.

```bash
python3 scripts/evaluate_project.py --full
(cd dashboard && npm ci && npm run check-data && npx tsc --noEmit && npm run lint && npm test)
(cd ebook_archive/RTU_Energy_Analytics_A_to_Z && python3 sources/build_ebook.py --verify)
```

## 라이선스

프로젝트 코드·데이터·전자책의 별도 이용 허가와 공개 범위는 아직 결정되지 않았다. 별도 `LICENSE`가 없는 현재 상태는 복제·수정·재배포 허가를 부여한다는 뜻이 아니며, `LEGAL-001`의 권리 보유자 결정이 필요하다. 전자책 조판에 포함된 Pretendard 글꼴만 SIL Open Font License 1.1을 따르며, 전문은 `ebook_archive/RTU_Energy_Analytics_A_to_Z/fonts/LICENSE-Pretendard.txt`에 보관한다.
