# RTU Power Efficiency Analysis

`rtu_data_full.csv`의 3,369만 건 RTU 계측값을 대상으로 데이터 품질, 전력 품질, 이상 노출, 설비별 상대 위험 구간을 분석한 프로젝트다. 실행 가능한 Jupyter Notebook, 요약 보고서, 결과 그림, 118쪽 한국어 전자책을 함께 제공한다.

> 이 저장소는 운영 텔레메트리를 포함하므로 기본적으로 비공개로 관리한다. 생산량이나 처리량 같은 산출 변수가 없어 실제 에너지 효율을 확정하지 않으며, 분석 결과는 현장 점검 후보를 정하는 근거로 사용한다.

## 주요 자료

- [전력 효율 분석 Notebook](RTU_Power_Efficiency_Analysis.ipynb)
- [Notebook 해설 스크립트](RTU_Power_Efficiency_Analysis_Explanation_Script.md)
- [기초 EDA Notebook](RTU_DATA_EDA.ipynb)
- [기초 EDA 보고서](RTU_DATA_EDA_REPORT.md)
- [RTU 전력 데이터 분석 A to Z 전자책](ebook_archive/RTU_Energy_Analytics_A_to_Z/editions/RTU_Energy_Analytics_A_to_Z_KO_v1.0.pdf)
- [데이터 다운로드 및 스키마](DATASET.md)

## 데이터 개요

| 항목 | 값 |
|---|---:|
| 행 | 33,696,013 |
| 열 | 19 |
| 설비 | 13개 |
| 로컬 기간 | 2024-12-01 00:00:00 ~ 2025-04-30 00:00:00 |
| 기본 간격 | 5초 |
| 원본 CSV | 4,909,245,995 bytes |
| Release ZIP | 1,546,475,080 bytes |

원본 ZIP은 Git 이력에 넣지 않고 비공개 저장소의 [`dataset-v1.0` Release](https://github.com/hyscodebase/rtu-power-efficiency-analysis/releases/tag/dataset-v1.0)에서 제공한다.

```bash
bash scripts/download_dataset.sh
```

자세한 무결성 검증 방법과 19개 컬럼 정의는 [DATASET.md](DATASET.md)를 참고한다.

## 빠른 시작

```bash
git clone https://github.com/hyscodebase/rtu-power-efficiency-analysis.git
cd rtu-power-efficiency-analysis

python3 -m venv .venv
source .venv/bin/activate
python3 -m pip install -r requirements.txt

bash scripts/download_dataset.sh
python3 rtu_eda.py
jupyter lab
```

`RTU_Power_Efficiency_Analysis.ipynb`에는 전수 분석 결과가 저장돼 있다. 대용량 원본을 다시 읽을 때는 메모리에 전체 CSV를 적재하지 않고 청크 스캔과 중간 캐시를 사용한다.

## 핵심 관찰

- 13개 설비에 각각 2,592,001행이 존재하며 결측치는 발견되지 않았다.
- `timestamp` 역행 13회와 중복 초과 키 추정 9,360건이 있어 시간축 해석에 주의가 필요하다.
- 15번 예비건조기와 17번 6호기는 프로젝트 기준 저역률 노출 후보가 각각 약 1.0125%, 0.9904%다.
- 13번 3호기는 평균 상전압 저하 후보가 약 0.5034%, 심한 상전압 저하 후보가 약 0.3472%다.
- 첫 30일과 마지막 30일 비교에서는 선택한 지표의 뚜렷한 장기 열화를 확인하지 못했다.
- 상별 역률과 P/Q 기반 역률이 일치하지 않아 계측 정의와 생성 관계를 현장에서 교차검증해야 한다.

위 수치는 고장 판정이나 공식 규격 위반을 뜻하지 않는다. 프로젝트의 임계값과 복합 점수는 조사 우선순위용 가설이다.

## 저장소 구조

```text
.
├── RTU_Power_Efficiency_Analysis.ipynb
├── RTU_DATA_EDA.ipynb
├── rtu_eda.py
├── eda_outputs/
├── rtu_efficiency_outputs/
├── ebook_archive/
├── scripts/
├── DATASET.md
└── requirements.txt
```

행 단위 결과와 100MiB를 넘는 집계 파일은 저장소에서 제외한다. 포함된 소형 요약 CSV와 그림은 Notebook 결과를 빠르게 검토하기 위한 산출물이다.

## 재현 환경

검증 환경은 Python 3.13, NumPy 2.4.4, pandas 3.0.2, Matplotlib 3.10.8, seaborn 0.13.2다. 정확한 설치 목록은 [requirements.txt](requirements.txt)에 있다.

## 라이선스

프로젝트 코드와 데이터의 별도 이용 허가는 지정하지 않았다. 전자책 조판에 포함된 Pretendard 글꼴은 SIL Open Font License 1.1을 따르며, 전문은 `ebook_archive/RTU_Energy_Analytics_A_to_Z/fonts/LICENSE-Pretendard.txt`에 보관한다.
