# 제6부. 실습 워크북

이 실습은 세 단계로 구성된다.

- 입문: `balanced_sample.csv`로 빠르게 개념을 익힌다.
- 중급: `window_15min.csv`와 결과 CSV로 기준선과 이상 탐지를 재현한다.
- 고급: `rtu_data_full.csv`를 청크로 읽어 전체 파이프라인을 재현한다.

실습 파일은 워크스페이스의 `rtu_efficiency_outputs` 폴더에 있다. 코드 버전 차이에 따라 표시 형식은 달라질 수 있으나 계산 원리는 동일하다.

---

## 실습 1. 전력과 에너지 손계산

### 목표

W와 Wh의 차이를 이해하고 5초 표본을 에너지로 변환한다.

### 문제

1. 유효전력 3,000W가 15분 동안 일정했다. 에너지를 Wh와 kWh로 계산하라.
2. 5초 표본의 유효전력이 2,800W라면 이 표본이 대표하는 에너지는 몇 Wh인가?
3. 180개 5초 표본의 평균전력이 3,050W라면 15분 에너지는 얼마인가?

### 풀이

```text
1) 3,000 W × 0.25 h = 750 Wh = 0.75 kWh
2) 2,800 W × 5 / 3,600 = 3.8889 Wh
3) 3,050 W × 0.25 h = 762.5 Wh
```

### Python 확인

```python
power_w = 3050
duration_h = 15 / 60
energy_wh = power_w * duration_h
print(energy_wh)  # 762.5
```

### 학습 체크

전력은 순간적인 사용 속도이고 에너지는 일정 시간 동안 누적된 양이다. 평균전력에 시간을 곱할 때 시간 단위를 반드시 hour로 맞춘다.

---

## 실습 2. 데이터 사전과 스키마 검사

### 목표

분석 전에 공통 schema v1의 정확한 ordered header와 bounded type probe를 자동으로 검사한다.

```python
from pathlib import Path
from rtu_schema import (
    DEFAULT_PREFLIGHT_ROWS,
    RTU_COLUMNS,
    RTU_SCHEMA_FINGERPRINT,
    preflight_rtu_csv,
)

data_path = Path("rtu_data_full.csv")
report = preflight_rtu_csv(data_path)

assert report.columns == RTU_COLUMNS
assert report.sampled_rows == DEFAULT_PREFLIGHT_ROWS == 4_096
assert report.schema_fingerprint == RTU_SCHEMA_FINGERPRINT
print(report.schema_version, report.schema_fingerprint)
```

schema v1의 정확한 19열 순서는 다음과 같다. 이 순서에서 벗어나거나 열이 하나라도 추가·누락·중복되면 실패한다.

```text
module(equipment),timestamp,localtime,operation,voltageR,voltageS,voltageT,voltageRS,voltageST,voltageTR,currentR,currentS,currentT,activePower,powerFactorR,powerFactorS,powerFactorT,reactivePowerLagging,accumActiveEnergy
```

현재 fingerprint는 `bfbae04acf003693e69b6507ed65e59927ffe8a0e0814b8f29652b1b1c1c61c0`이다.

### 확장 문제

1. 컬럼 순서가 바뀌면 어떤 오류로 중단되는가?
2. `activePower`가 `active_power`로 바뀌면 어떤 결과가 나오는가?
3. 4,097번째 행에서 `timestamp`가 숫자가 아니면 preflight와 공통 전 청크 validator는 각각 언제 실패하는가?

### 해설

preflight는 원본 해시나 전수 scan 전에 header와 선두 4,096개 데이터 행을 검사한다. 논리형과 `localtime` 달력 형식이 맞지 않으면 basename·행·열·오류 종류만 보고하며 절대경로, 원시 행과 설비값은 노출하지 않는다. 그러나 이는 전체 pre-pass가 아니므로 4,097번째 이후도 검증됐다는 뜻은 아니다. 본 scan의 모든 후속 청크를 wide/lossless 형태로 읽고 공통 논리 계약을 검증한 뒤 consumer dtype으로 정규화해야 뒤쪽 schema drift도 fail-closed로 차단된다. 단위와 계측 의미는 이 구조 검사와 별도로 현장 문서에서 확인한다.

---

## 실습 3. 4.57GiB CSV를 청크로 읽기

### 목표

전체 파일을 메모리에 적재하지 않고 행 수와 설비별 개수를 계산한다.

```python
from collections import Counter
from pathlib import Path
import pandas as pd
from rtu_schema import (
    build_pandas_read_csv_options,
    preflight_rtu_csv,
    validate_and_normalize_rtu_frame,
)

rows = 0
module_counts = Counter()
data_path = Path("rtu_data_full.csv")
preflight_rtu_csv(data_path)

selected_columns = ["module(equipment)", "activePower"]

with pd.read_csv(
    data_path,
    chunksize=600_000,
    **build_pandas_read_csv_options(),
) as reader:
    for chunk_no, raw in enumerate(reader, start=1):
        chunk = validate_and_normalize_rtu_frame(
            raw,
            module_dtype="category",
            float_dtype="float32",
            source_name=data_path.name,
            row_offset=rows,
        )
        rows += len(chunk)
        selected = chunk[selected_columns]
        module_counts.update(
            selected["module(equipment)"].value_counts().to_dict()
        )
        if chunk_no % 5 == 0:
            print(chunk_no, f"{rows:,}")

print(f"total rows: {rows:,}")
print(module_counts)
```

### 생각해 볼 점

- exact 19열 계약을 우회하지 않도록 원본은 전 열을 검증하고 필요한 열은 그 뒤 선택한다.
- wide parse 뒤 명시적 범위·유한성 검증을 마친 다음 dtype을 좁혀야 한다.
- 청크별 평균을 단순 평균하면 청크 크기가 다를 때 편향된다.

### 올바른 전체 평균

```python
total_sum = 0.0
total_count = 0

preflight_rtu_csv(data_path)
row_offset = 0
with pd.read_csv(
    data_path,
    chunksize=600_000,
    **build_pandas_read_csv_options(),
) as reader:
    for raw in reader:
        chunk = validate_and_normalize_rtu_frame(
            raw,
            module_dtype="category",
            float_dtype="float32",
            source_name=data_path.name,
            row_offset=row_offset,
        )
        row_offset += len(chunk)
        values = chunk["activePower"].astype("float64")
        total_sum += values.sum()
        total_count += values.count()

overall_mean = total_sum / total_count
```

청크 평균의 평균이 아니라 합계와 유효 개수를 누적한다.

---

## 실습 4. timestamp 역행 찾기

### 목표

설비별 시간 차이를 계산하고 비증가 행을 찾는다.

```python
import pandas as pd
from pathlib import Path
from rtu_schema import (
    build_pandas_read_csv_options,
    preflight_rtu_csv,
    validate_and_normalize_rtu_frame,
)

cols = ["module(equipment)", "timestamp", "localtime"]
data_path = Path("rtu_data_full.csv")
preflight_rtu_csv(data_path)
raw_sample = pd.read_csv(
    data_path,
    nrows=3_000_000,
    **build_pandas_read_csv_options(),
)
sample = validate_and_normalize_rtu_frame(
    raw_sample,
    module_dtype="category",
    float_dtype="float32",
    source_name=data_path.name,
)[cols]

sample["timestamp_diff_ms"] = (
    sample.groupby("module(equipment)")["timestamp"].diff()
)

bad = sample.loc[sample["timestamp_diff_ms"] <= 0]
print(bad.head())
```

전체 파일에서는 청크 경계의 이전 행을 다음 청크로 전달해야 한다. 그렇지 않으면 경계에 있는 역행을 놓칠 수 있다.

### localtime 파싱

```python
sample["local_datetime"] = pd.to_datetime(
    sample["localtime"].astype(str),
    format="%Y%m%d%H%M%S",
    errors="coerce",
)
```

### 해설

이 데이터에서 `timestamp-localtime` 오프셋은 +8시간 22,042,800행과 +7시간 11,653,213행이며, 2025-03-09 03:00 `localtime` 경계에서 바뀐다. 이때 `timestamp`는 설비별로 -3,595,000ms, 총 13회 역행한다. 특정 시간대나 실제 DST 원인이라고 단정하지 않는다. 현재 `localtime`은 timezone-naive 달력축, `timestamp`는 보존할 품질 필드다. 인접 `(설비, timestamp)` 중복은 0건이지만 비인접 중복 키는 9,360개로 추정되므로 `drop_duplicates`나 `DISTINCT`로 행을 조용히 제거하지 않는다.

---

## 실습 5. 한 행에서 전력 KPI 만들기

### 목표

VI 가중 PF, P/Q PF, 불평형, I² 손실 프록시를 직접 계산한다.

```python
import numpy as np
import pandas as pd

df = pd.read_csv("rtu_efficiency_outputs/balanced_sample.csv")

phase_v = df[["voltageR", "voltageS", "voltageT"]].astype(float)
line_v = df[["voltageRS", "voltageST", "voltageTR"]].astype(float)
phase_i = df[["currentR", "currentS", "currentT"]].astype(float)
phase_pf = df[["powerFactorR", "powerFactorS", "powerFactorT"]].astype(float)

mean_i = phase_i.mean(axis=1)
mean_line_v = line_v.mean(axis=1)
vi = phase_v.to_numpy() * phase_i.to_numpy()
vi_sum = vi.sum(axis=1)

df["pf_vi_weighted"] = (vi * phase_pf.to_numpy()).sum(axis=1) / vi_sum
df["pf_pq"] = 100 * df["activePower"] / np.hypot(
    df["activePower"], df["reactivePowerLagging"]
)
df["current_unbalance"] = (
    phase_i.sub(mean_i, axis=0).abs().max(axis=1) / mean_i * 100
)
df["line_voltage_unbalance"] = (
    line_v.sub(mean_line_v, axis=0).abs().max(axis=1) / mean_line_v * 100
)
df["i2_loss_proxy"] = (
    phase_i.pow(2).sum(axis=1) / (3 * mean_i.pow(2)) - 1
) * 100

print(df[[
    "pf_vi_weighted", "pf_pq", "current_unbalance",
    "line_voltage_unbalance", "i2_loss_proxy",
]].describe())
```

`pf_pq`는 `activePower`와 `reactivePowerLagging`의 단위·배율이 호환된다는 가설 아래 계산하는 진단 비율이다. 현장 단위가 확인되기 전에는 물리적 역률의 독립 검증값으로 확정하지 않는다.

### 검산 질문

1. 세 상전류가 모두 같으면 전류 불평형과 I² 프록시는 얼마인가?
2. Q가 0이면 P/Q PF는 얼마인가?
3. 상별 PF의 단순 평균과 VI 가중 평균은 언제 크게 달라지는가?

### 정답

1. 두 값 모두 0이다.
2. P가 양수라면 100%다.
3. 상별 V×I 크기가 크게 다르고 PF도 상마다 다를 때다.

---

## 실습 6. 5초를 15분으로 집계하기

### 목표

시간 기반 resampling과 coverage를 이해한다.

```python
import pandas as pd

df = pd.read_csv(
    "rtu_efficiency_outputs/balanced_sample.csv",
    parse_dates=["local_datetime"],
)

one = df.loc[df["module(equipment)"] == "1(PM-3)"].copy()
one = one.set_index("local_datetime").sort_index()

agg = one.resample("15min").agg(
    rows=("activePower", "size"),
    active_power_mean=("activePower", "mean"),
    active_power_min=("activePower", "min"),
    active_power_max=("activePower", "max"),
)

agg["coverage"] = agg["rows"] / 180
```

균형 표본은 원시 5초 그리드의 일부만 뽑은 것이므로 coverage가 매우 낮다. 실제 15분 집계는 전체 원본 또는 `window_15min.csv`를 사용해야 한다. 이 실습은 API 사용법을 익히기 위한 것이다.

### 가중 평균 주의

청크별 15분 평균을 다시 합칠 때는 단순 평균하지 않는다.

```text
최종 평균 = 모든 청크의 합계 합 / 모든 청크의 행 수 합
```

### 확인 문제

1. 정상 15분 window의 기대 행 수는 왜 180인가?
2. coverage 80%를 행 수로 바꾸면 몇 개인가?
3. 100행 평균 10과 20행 평균 20의 전체 평균을 계산하라.

### 정답

1. `15×60/5=180`이다.
2. 144행이다.
3. `(100×10 + 20×20)/120 = 11.6667`이다.

---

## 실습 7. median, MAD, robust z 손계산

### 목표

극단값이 평균·표준편차와 중앙값·MAD에 미치는 차이를 이해한다.

데이터가 `[10, 10, 11, 11, 12, 12, 13, 100]`이라고 하자.

```python
import numpy as np

x = np.array([10, 10, 11, 11, 12, 12, 13, 100], dtype=float)
median = np.median(x)
mad = np.median(np.abs(x - median))
scale = 1.4826 * mad
robust_z = (x - median) / scale

print("mean", x.mean())
print("median", median)
print("std", x.std(ddof=1))
print("MAD", mad)
print("scale", scale)
print("robust z", robust_z)
```

100이라는 값 때문에 평균과 표준편차는 크게 움직인다. 중앙값과 MAD는 중심부 값을 더 안정적으로 표현한다.

### MAD가 0일 때

값 대부분이 같은 경우 MAD가 0일 수 있다. 0으로 나누면 안 되므로 다음 fallback을 사용할 수 있다.

1. 동일 설비 전체 MAD
2. 전체 데이터 MAD
3. 도메인에서 정의한 최소 scale

fallback을 사용했다면 결과 메타데이터에 남겨야 한다.

---

## 실습 8. 원시 run 추출

### 목표

서로 5초 간격으로 이어진 이상행을 사건으로 묶는다.

```python
import pandas as pd

anomalies = pd.read_csv(
    "rtu_efficiency_outputs/row_level_anomalies.csv",
    parse_dates=["local_datetime"],
)

# 임계값을 바꿔 재실행했다면 scan_metadata.json의
# row_anomaly_cache.truncated를 먼저 확인한다. true이면 아래 run은
# 보존된 source-order head 범위의 상세 결과다.

flagged = anomalies.loc[anomalies["low_pf_flag"]].copy()
flagged = flagged.sort_values(["module(equipment)", "local_datetime"])

gap = flagged.groupby("module(equipment)")["local_datetime"].diff()
new_run = gap.ne(pd.Timedelta(seconds=5)) | gap.isna()
flagged["run_id"] = new_run.groupby(flagged["module(equipment)"]).cumsum()

runs = flagged.groupby(["module(equipment)", "run_id"]).agg(
    start=("local_datetime", "min"),
    end=("local_datetime", "max"),
    rows=("local_datetime", "size"),
).reset_index()

runs["exposure_seconds"] = runs["rows"] * 5
runs["elapsed_seconds"] = (
    runs["end"] - runs["start"]
).dt.total_seconds()
```

### 비교

3개 행이 연속되면 `exposure_seconds=15`, `elapsed_seconds=10`이다. 보고서에서 어느 정의를 썼는지 반드시 밝힌다.

---

## 실습 9. 위험 점수 가중치 민감도

### 목표

가중치를 바꿀 때 후보 순위가 얼마나 달라지는지 확인한다.

```python
import pandas as pd

scored = pd.read_csv(
    "rtu_efficiency_outputs/scored_15min_windows.csv",
    parse_dates=["window_start"],
)

base_weights = {
    "load_z": 0.20,
    "pf_z": 0.15,
    "reactive_z": 0.10,
    "current_imbalance_z": 0.10,
    "voltage_imbalance_z": 0.05,
    "i2_loss_z": 0.05,
    "low_pf_exposure_score": 0.20,
    "low_voltage_exposure_score": 0.15,
}

pf_focused = base_weights.copy()
pf_focused["pf_z"] = 0.25
pf_focused["load_z"] = 0.10

def calculate_score(frame, weights):
    result = 0.0
    for col, weight in weights.items():
        result = result + weight * frame[col].clip(lower=0, upper=6)
    return result

scored["score_base"] = calculate_score(scored, base_weights)
scored["score_pf_focused"] = calculate_score(scored, pf_focused)

top_base = scored.nlargest(100, "score_base").index
top_pf = scored.nlargest(100, "score_pf_focused").index
overlap = len(set(top_base) & set(top_pf))
print("top-100 overlap:", overlap)
```

### 해석

상위 후보 중 겹치는 비율이 낮으면 가중치에 매우 민감한 점수다. 현장 라벨과 조사 비용을 이용해 가중치를 검증해야 한다.

---

## 실습 10. 현장 검증 보고서 작성

### 목표

분석 결과를 과장 없이 조치 가능한 문장으로 바꾼다.

### 나쁜 예

> 예비건조기의 효율이 1.0125% 감소했고 26,244건의 고장이 발생했다.

### 좋은 예

> 분석 기준인 평균 상별 PF 85% 미만 행이 15번 예비건조기의 2,592,001행 중 26,244행에서 관측돼 노출률은 1.0125%였다. 대부분 단일 5초 표본이며 최대 노출시간 환산값은 15초다. P/Q PF와 P-VI 관계가 phase PF와 일치하지 않으므로 실제 효율 손실 또는 고장으로 확정하지 않고 PF 태그 매핑과 원계기 로그를 우선 대조한다.

### 작성 과제

13번 3호기의 저전압 결과를 다음 항목으로 작성하라.

1. 관측 사실
2. 분석 기준
3. 빈도와 지속성
4. 미확정 사항
5. 현장 확인 요청

### 모범 답안

> 평균 상전압 210V 미만 값이 13번 3호기에서만 13,049행 관측됐고 설비 내 노출률은 0.5034%였다. 이 중 어느 한 상이 198V 미만인 행은 9,000개였다. 원시 run의 중앙 노출시간 환산값은 5초, 최대는 10초이며 월별 노출률은 약 0.5%로 유지됐다. 현재 자료만으로 실제 전압 sag, 센서 이상, 태그 또는 생성 규칙 문제를 구분할 수 없다. 해당 timestamp의 원계기 로그와 독립 전압계, 통신 상태를 대조해야 한다.

---

# 부록 A. 공식과 단위 치트시트

## A.1 기본 단위

| 물리량 | 기호 | 단위 | 관계 |
|---|---|---|---|
| 전압 | V | volt | 전위차 |
| 전류 | I | ampere | 전하 흐름 |
| 저항 | R | ohm | `R=V/I` |
| 유효전력 | P | W | 실제 일에 기여 |
| 무효전력 | Q | var | 장에 저장·반환되는 교류 성분 |
| 피상전력 | S | VA | 전압·전류 용량 |
| 에너지 | E | Wh | `E=P×time` |
| 역률 | PF | 무차원 또는 % | `PF=P/S` |

이 표와 아래 공식은 단위가 확인된 일반 전기공학 치트시트다. 사례 데이터의 기본 모드는 `activePower`와 `accumActiveEnergy`를 native 값으로 유지하고 SI 에너지 변환과 계수기-적분 비교를 하지 않는다.

## A.2 핵심 공식

```text
옴의 법칙              V = I × R
직류/저항부하 전력      P = V × I
피상전력               S = sqrt(P² + Q²)
P/Q 역률               PF = P / sqrt(P² + Q²)
평형 3상 유효전력       P = sqrt(3) × V_LL × I_L × PF
에너지                 Wh = W × hour
5초 인접구간 적분       Wh = sum(i=1..N-1, P_i × 5 / 3600)
전류 불평형            100 × max(|I_i-I_mean|) / I_mean
선간전압 불평형        100 × max(|V_LL,i-V_LL,mean|) / V_LL,mean
I² 손실 프록시         100 × [sum(I_i²)/(3×I_mean²)-1]
VI 가중 PF             sum(V_i I_i PF_i) / sum(V_i I_i)
MAD                    median(|x-median(x)|)
robust scale           1.4826 × MAD
robust z               (x-median) / robust scale
노출률                 이상행 / 전체행 × 100
상대 초과전력          max(P_observed - upper, 0)
상대 초과에너지        상대 초과전력 × 시간(h)
SEC                    에너지 / 생산량
```

## A.3 단위 변환

```text
1 kW = 1,000 W
1 kWh = 1,000 Wh
5 seconds = 5/3600 hour
15 minutes = 0.25 hour
1 percentage point = 두 퍼센트 값의 산술 차이 1
```

---

# 부록 B. RTU 19개 컬럼 데이터 사전

| 컬럼 | 역할 | 이 프로젝트의 처리 | 주의점 |
|---|---|---|---|
| `module(equipment)` | 설비 식별 | 그룹 키 | 상·하위 계량점 여부 확인 |
| `timestamp` | epoch ms 품질 필드 | 원값·오프셋·rollback 보존 | +8h/+7h, 13건 rollback, 비인접 중복 추정 |
| `localtime` | timezone-naive 로컬 문자열 시각 | 현재 달력축 | `%Y%m%d%H%M%S` 파싱, 절대시각 아님 |
| `operation` | 상태 코드 | 분포 확인 | 전 행 1, 의미 사전 필요 |
| `voltageR/S/T` | 상전압 | 평균, 저전압 플래그, VI PF | 기준점·결선 확인 |
| `voltageRS/ST/TR` | 선간전압 | 불평형 계산 | 상전압 파생값인지 검증 |
| `currentR/S/T` | 상전류 | 평균, 불평형, I² 프록시 | CT 비율·극성 확인 |
| `activePower` | 유효전력 태그 | native 평균·시간 누적·기준선 | 기본 단위 미확정, 확인 전 W/kW 변환 금지 |
| `powerFactorR/S/T` | 상별 PF | 단순평균 플래그, VI 가중 평균 | 0~100 스케일, 생성식 불일치 |
| `reactivePowerLagging` | 지상 무효전력 | Q/P, P/Q PF | var 단위와 부호 정의 확인 |
| `accumActiveEnergy` | 누적 유효에너지 태그 | native 마지막-처음 | 기본 단위 미확정, 확인 전 Wh/kWh 변환·적분 비교 금지 |

---

# 부록 C. 결과 파일 안내

| 파일 | 용도 | 추천 사용자 |
|---|---|---|
| `window_15min.csv` | 전수 15분 집계 캐시 | 데이터 분석가 |
| `balanced_sample.csv` | 설비별 균형 표본 | 입문 실습·분포 시각화 |
| `row_level_anomalies.csv` | 저역률·저전압 원시행, 최대 100,000행; metadata의 `truncated` 확인 | 현장 대조 |
| `timestamp_anomalies.csv` | 시간 역행 지점 | 데이터 엔지니어 |
| `module_diagnostic_summary.csv` | 설비별 KPI·노출률 | 운영 관리자 |
| `meter_consistency_summary.csv` | 단위 독립 PF 관계 진단; 계수기-적분 비교는 confirmed 모드만 | 계측 담당자 |
| `anomaly_runs.csv` | 보존된 이상행의 run; 현재 정식 결과는 미절단 | 상세 조사 |
| `anomaly_run_summary.csv` | run 요약과 source 보존·절단 상태 | 보고서 |
| `monthly_anomaly_exposure.csv` | 월별 노출률 | 추세 확인 |
| `scored_15min_windows.csv` | 모든 window 점수 | 모델 개발 |
| `top_risk_windows.csv` | 최고 위험 후보 | 점검 우선순위 |
| `top_relative_excess_windows.csv` | 상대 초과 `activePower` native 후보 | 부하 패턴 조사 |
| `persistent_15min_episodes.csv` | 연속 watch 구간 | 운영 검토 |
| `daily_equipment_metrics.csv` | 설비별 일 KPI | 장기 추세 |
| `early_vs_late_30day.csv` | 첫·마지막 30일 비교 | 요약 보고 |

---

# 부록 D. 데이터 품질 체크리스트

## 입력과 스키마

- [ ] 원본 파일 경로와 버전을 기록했다.
- [ ] schema v1의 정확한 19열 ordered header와 선두 4,096행 preflight를 통과했다.
- [ ] preflight 이후 모든 원본 청크를 wide parse하고 공통 계약을 검증한 뒤 dtype을 정규화했다.
- [ ] 단위와 계측 정의를 데이터 사전에서 확인했다.
- [ ] 미확정 단위는 native로 보존하고 SI 변환·계수기-적분 비교를 비활성화했다.
- [ ] 설비 식별자와 상·하위 계측 관계를 확인했다.

## 시간

- [ ] timezone과 epoch 단위를 확인했다.
- [ ] `timestamp-localtime` 오프셋 변화와 rollback을 별도 품질 필드로 보존했다.
- [ ] 설비별 단조 증가 여부를 확인했다.
- [ ] 중복 키를 인접 중복과 전체 중복으로 나누어 검사했다.
- [ ] 시간 provenance 확인 전 `timestamp` 충돌 행을 조용히 제거하지 않았다.
- [ ] 누락 간격과 불규칙 샘플링을 확인했다.
- [ ] 집계 기준의 closed/label/origin을 기록했다.

## 값과 물리식

- [ ] 결측, 무한대, 비양수 전압·전력을 검사했다.
- [ ] PF 스케일과 부호를 확인했다.
- [ ] P, Q, S, PF 관계를 교차검증했다.
- [ ] 상전압과 선간전압 관계를 검증했다.
- [ ] 누적 에너지 reset과 rollover를 확인했다.
- [ ] CT/PT 비율과 극성을 확인했다.

## 집계와 모델

- [ ] window 기대 행 수와 coverage를 정의했다.
- [ ] 평균 재결합 시 합계와 count를 사용했다.
- [ ] 설비별 또는 운전 조건별 기준선을 사용했다.
- [ ] threshold가 프로젝트 설정인지 표준 기준인지 구분했다.
- [ ] 점수 가중치와 clipping을 기록했다.
- [ ] 후보와 확정 고장을 구분했다.

## 보고와 운영

- [ ] 결과 문장에 분모와 기간을 포함했다.
- [ ] native 시간 누적값을 단위 확인 전 에너지로, 생산량 확인 전 절감량으로 표현하지 않았다.
- [ ] 이중계상 가능한 설비 에너지를 합산하지 않았다.
- [ ] 현장 검증 항목과 담당자를 지정했다.
- [ ] 규칙·코드·데이터 버전을 보존했다.

---

# 부록 E. A-Z 용어집

**Active Power, 유효전력**  실제 일과 열로 변환되는 전력 성분. 기호 P, 단위 W.

**Baseline, 기준선**  정상 또는 기대 상태를 표현하는 비교 기준. 전체 평균보다 운전 조건을 반영한 기준선이 유용하다.

**Cache, 캐시**  반복 실행을 빠르게 하기 위해 저장한 중간 산출물. 유효성 조건을 함께 관리해야 한다.

**Coverage, 커버리지**  기대 표본 수 중 실제로 존재하는 표본의 비율.

**Current Unbalance, 전류 불평형**  세 상전류가 평균에서 벗어난 정도.

**EDA, 탐색적 데이터 분석**  가정을 성급히 고정하기 전에 분포, 구조, 이상, 관계를 그래프와 통계로 탐색하는 접근.

**Energy, 에너지**  일정 시간 누적된 전력량. 단위 Wh 또는 kWh.

**Epoch Time**  기준 시점부터 경과한 시간으로 표현한 숫자형 시각.

**Hour-of-Week**  일주일 168시간을 0~167로 표현한 조건 변수.

**I² Loss Proxy**  같은 평균 전류에서 불평형으로 인해 전류 제곱합이 증가한 정도를 나타내는 상대 지표.

**MAD, Median Absolute Deviation**  중앙값에서의 절대편차의 중앙값. 극단값에 강건한 산포 지표.

**Operation Code**  설비 상태를 나타내도록 설계된 코드. 데이터 사전 없이 의미를 추정하면 안 된다.

**Outlier, 이상치**  다른 관측값과 비정상적으로 멀리 떨어진 값. 오류일 수도 실제 현상일 수도 있다.

**Power Factor, 역률**  피상전력 중 유효전력의 비율. 정의와 측정 방식 확인이 필요하다.

**Percentage Point, 퍼센트포인트**  두 퍼센트 값의 산술 차이.

**Reactive Power, 무효전력**  교류 시스템에서 장에 저장됐다 되돌아오는 전력 성분. 기호 Q, 단위 var.

**Resampling, 리샘플링**  시계열을 다른 시간 간격으로 집계하거나 재구성하는 과정.

**Robust Statistics, 강건 통계**  이상치와 긴 꼬리의 영향을 덜 받도록 설계한 통계 방법.

**RTU, Remote Terminal Unit**  현장 신호를 수집하고 상위 시스템과 통신하는 원격 단말 장치.

**Run**  같은 유형의 이상 플래그가 연속된 원시 구간.

**SCADA**  원격 감시와 제어를 수행하는 산업 제어 시스템.

**SEC, Specific Energy Consumption**  생산 단위당 에너지 소비량.

**Three-Phase System, 삼상 계통**  위상이 서로 다른 세 교류 상으로 전력을 전달하는 시스템.

**Timestamp Rollback, 시간 역행**  뒤의 행이 앞 행보다 이른 timestamp를 갖는 현상.

**Voltage Sag**  전압이 짧은 시간 감소하는 전력 품질 현상. 판단에는 정의된 지속시간과 RMS 측정 조건이 필요하다.

**Watch Episode**  상대 위험 점수가 높은 집계 window가 연속된 점검 후보.

**Window**  분석을 위해 시계열을 묶은 고정 또는 이동 시간 구간.

**Z-score**  관측값이 중심에서 몇 scale 떨어졌는지 표현한 값.

---

# 부록 F. 참고 자료와 더 공부할 곳

아래 자료는 개념을 확장하기 위한 공식·1차 출처다. 이 책은 내용을 그대로 복제하지 않고 RTU 프로젝트에 맞게 재구성했다.

1. NIST/SEMATECH, **Exploratory Data Analysis**  
   <https://www.itl.nist.gov/div898/handbook/eda/eda_d.htm>

2. NIST/SEMATECH, **What is EDA?**  
   <https://itl.nist.gov/div898/handbook/eda/section1/eda11.htm>

3. NIST/SEMATECH, **Measures of Scale**, MAD와 강건 산포 설명  
   <https://itl.nist.gov/div898/handbook/eda/section3/eda356.htm>

4. NIST/SEMATECH, **Detection of Outliers**, 수정 z-score와 MAD  
   <https://itl.nist.gov/div898/handbook/eda/section3/eda35h.htm>

5. NIST SP 800-82 Rev. 3, **Guide to Operational Technology Security**  
   <https://csrc.nist.gov/pubs/sp/800/82/r3/final>

6. pandas, **read_csv API**, `chunksize`와 `TextFileReader`  
   <https://pandas.pydata.org/docs/reference/api/pandas.read_csv.html>

7. pandas, **Time Series / Date Functionality**, resampling  
   <https://pandas.pydata.org/docs/user_guide/timeseries.html>

8. pandas, **Group by: split-apply-combine**  
   <https://pandas.pydata.org/pandas-docs/stable/user_guide/groupby.html>

9. NumPy, **Statistics Reference**  
   <https://numpy.org/doc/stable/reference/routines.statistics.html>

10. U.S. Department of Energy, **Reducing Power Factor Cost**  
    <https://www.energy.gov/sites/prod/files/2014/04/f15/mc60405.pdf>

11. U.S. Department of Energy, **Eliminate Voltage Unbalance**  
    <https://www.energy.gov/sites/prod/files/2014/04/f15/eliminate_voltage_unbalanced_motor_systemts7.pdf>

12. U.S. Department of Energy, **Improving Motor and Drive System Performance**  
    <https://www.energy.gov/sites/prod/files/2014/04/f15/amo_motors_sourcebook_web.pdf>

## 프로젝트 내부 자료

- `RTU_Power_Efficiency_Analysis.ipynb`
- `RTU_Power_Efficiency_Analysis_Explanation_Script.md`
- `rtu_efficiency_outputs/module_diagnostic_summary.csv`
- `rtu_efficiency_outputs/meter_consistency_summary.csv`
- `rtu_efficiency_outputs/anomaly_run_summary.csv`
- `rtu_efficiency_outputs/early_vs_late_30day.csv`

---

# 학습을 마치며

RTU 전력 데이터 분석의 핵심은 복잡한 모델이 아니다. 먼저 전기량의 정의를 이해하고, 시간축과 단위를 검증하며, 데이터가 물리식과 일치하는지 확인해야 한다. 그다음에야 분포, 기준선, 이상치, 지속성, 추세를 해석할 수 있다.

이 프로젝트의 가장 중요한 학습 결과는 다음과 같다.

1. 결측이 0이어도 데이터가 완벽한 것은 아니다.
2. timestamp가 틀리면 모든 시간 집계가 틀릴 수 있다.
3. 같은 역률이라는 이름의 필드도 계산 정의가 다를 수 있다.
4. 대용량 데이터는 전수 집계와 균형 표본의 역할을 나눠 처리한다.
5. 임계값은 질문을 만드는 도구이지 고장을 확정하는 판결이 아니다.
6. 지속성, 조건부 기준선, 물리 교차검증을 함께 봐야 한다.
7. 생산량이 없으면 실제 에너지 효율을 확정할 수 없다.
8. 분석의 끝은 그래프가 아니라 현장 검증과 더 나은 데이터 설계다.

이 원칙을 지키면 새로운 설비와 새로운 RTU 파일을 만나도 흔들리지 않는 분석 순서를 만들 수 있다.
