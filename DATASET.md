# RTU Dataset

## 배포 계획과 현재 상태

원본 CSV는 4.57GiB로 GitHub 일반 Git의 파일 제한을 넘는다. 저장소 복제 속도와 Git 이력을 보호하기 위해 압축 파일을 `dataset-v1.0` Release asset으로 배포하는 것이 계획이며, Git에서는 제외한다.

| 항목 | 값 |
|---|---|
| Release tag | `dataset-v1.0` |
| Asset | `rtu_data_full.csv.zip` |
| ZIP 크기 | 1,546,475,080 bytes |
| 압축 해제 크기 | 4,909,245,995 bytes |
| CSV 행 수 | 33,696,013 |
| ZIP SHA-256 | `0141f850d2bf5598dbeada91182da66a89729e051f5c869135fa85c87ba042d8` |
| CSV SHA-256 | `3b4e1ff2125ca64612837530a8612fa7f044f398e508e00026097fc788d0dce5` |

2026-07-14 원격 확인 기준으로 저장소는 `PUBLIC`이고 `dataset-v1.0` Release는 아직 게시되지 않았다. 이는 비공개 운영 방침과 불일치하며 `SEC-001`·`DIST-001`의 사용자 결정 대기 상태다. 따라서 새 clone에서는 아래 다운로드 명령으로 원본을 받을 수 없고, 문서의 Release 경로를 현재 사용 가능한 배포로 해석하면 안 된다. Release가 승인·게시될 경우에는 저장소 읽기 권한과 인증된 GitHub CLI를 요구하는 비공개 배포를 기본안으로 한다.

## 다운로드

자동 다운로드, ZIP·CSV 해시 검증, 압축 해제를 한 번에 실행한다. 기존 CSV가 있으면 Release가 없어도 로컬 파일의 크기·SHA-256·schema를 다시 검사한다. CSV가 없으면 현재는 게시된 Release가 없으므로 다운로드 단계에서 실패한다. 손상된 기존 파일은 덮어쓰거나 정상으로 간주하지 않고 실패하며, 새 CSV는 같은 디렉터리의 임시 파일로 검증을 끝낸 뒤 원자적으로 이동한다.

```bash
bash scripts/download_dataset.sh
```

Release 게시 후 수동으로 받으려면 다음 명령을 사용한다. 검증기는 ZIP SHA-256과 내부 schema를 먼저 확인하고, 임시 압축 해제 파일의 CSV SHA-256까지 일치할 때만 정식 파일로 원자 이동한다.

```bash
gh release download dataset-v1.0 \
  --repo hyscodebase/rtu-power-efficiency-analysis \
  --pattern 'rtu_data_full.csv.zip'

python3 scripts/verify_dataset.py \
  --archive rtu_data_full.csv.zip \
  --archive-checksum data/rtu_data_full.csv.zip.sha256 \
  --csv rtu_data_full.csv \
  --csv-checksum data/rtu_data_full.csv.sha256
```

다운로드 후 프로젝트 루트에 검증된 `rtu_data_full.csv`가 있어야 Notebook과 `rtu_eda.py`가 기본 설정으로 파일을 찾는다. 손상 오류가 나면 기존 파일을 보존한 채 원인을 확인하고, 필요할 때 사용자가 명시적으로 이동·삭제한 뒤 다시 실행한다.

## 데이터 스키마

| 컬럼 | 설명 |
|---|---|
| `module(equipment)` | 설비 식별자와 설비명 |
| `timestamp` | Unix epoch 기반 밀리초 시각 |
| `localtime` | `YYYYMMDDhhmmss` 형식 로컬 시각 |
| `operation` | 운전 상태 태그 |
| `voltageR`, `voltageS`, `voltageT` | R/S/T상 전압 |
| `voltageRS`, `voltageST`, `voltageTR` | RS/ST/TR 선간전압 |
| `currentR`, `currentS`, `currentT` | R/S/T상 전류 |
| `activePower` | 유효전력 |
| `powerFactorR`, `powerFactorS`, `powerFactorT` | R/S/T상 역률 백분율 |
| `reactivePowerLagging` | 지상 무효전력 |
| `accumActiveEnergy` | 누적 유효에너지 계수기 |

단위와 태그 정의는 원계기 사양 및 현장 메타데이터로 재확인해야 한다. 특히 `activePower`, `reactivePowerLagging`, `accumActiveEnergy`의 단위는 컬럼명만으로 확정하지 않는다.

### 원본 CSV schema drift 계약

`rtu_schema.py`의 schema v1이 위 19개 컬럼의 **이름과 순서 전체**를 단일 계약으로 관리한다. 누락·추가·재정렬·중복 컬럼은 모두 허용하지 않으며 현재 schema fingerprint는 `bfbae04acf003693e69b6507ed65e59927ffe8a0e0814b8f29652b1b1c1c61c0`이다.

다운로드 검증, 기초 EDA, 상세 scanner와 상세 Notebook은 전체 SHA 계산이나 전수 scan 전에 같은 preflight를 실행한다. 이 단계는 선두 4,096개 데이터 행에서 다음을 확인한다.

- 모든 행의 필드 수가 19개인지 확인한다.
- `timestamp`, `localtime`, `accumActiveEnergy`는 int64 범위 정수, `operation`은 int8 범위 정수로 제한한다.
- 계측 열은 명시된 결측 토큰 또는 공통 float32 유한 범위 안의 실수만 허용한다.
- 설비 식별자는 빈 문자열·예약 결측 토큰을 허용하지 않고, `localtime`은 실제 달력으로 파싱 가능한 14자리 `YYYYMMDDhhmmss`이며 연도는 1000~9999여야 한다.
- 오류에는 원시 계측값이나 설비명을 쓰지 않고 행 번호·컬럼·기대 타입만 기록한다.

CSV에는 파일 전체 dtype metadata가 없으므로 bounded preflight만으로 뒤쪽 모든 행의 타입을 미리 증명할 수는 없다. 별도 4.9 GB 전수 pre-pass를 추가하지 않는 대신 본 scan에서 **모든 청크를 wide/lossless 형태로 읽고 논리 타입·정확한 범위·필드 수·달력값을 검증한 뒤에만** EDA의 `category`/`float64` 또는 상세 scanner의 `string`/`float32`로 정규화한다. Python CSV engine, 명시적 NA 정책, `skip_blank_lines=False`, `on_bad_lines="error"`도 계약에 고정해 늦은 추가 필드나 빈 행을 metadata commit 전에 차단한다. 정식 배포 파일은 이 구조 계약과 별도로 committed CSV SHA-256이 byte 단위 동일성을 보장한다.

## 시간축 계약 (Time-axis contract)

`timestamp`와 `localtime`은 같은 시각을 서로 다른 형식으로 표현한 완전히 교환 가능한 컬럼이 아니다. 현재 분석은 다음 계약을 따른다.

- **분석 달력 축은 `localtime`이다.** 일·시간·월 단위 집계, 표시용 날짜, 파일 순서의 시계열 구간은 `YYYYMMDDhhmmss`를 파싱한 `localtime`을 사용한다. `localtime`에는 IANA 시간대나 UTC 오프셋 정보가 없으므로, 이는 검증된 절대시각이 아니라 현재 데이터에서 연속적으로 증가하는 로컬 벽시계 축이다.
- **`timestamp`는 보존해야 할 원계측 품질 필드다.** epoch millisecond 값 자체와 `localtime`의 차이를 검사하되, 현재는 달력 집계나 유일 행 키로 사용하지 않는다.
- 전체 스캔에서 `timestamp - localtime`은 `+8시간` 22,042,800행과 `+7시간` 11,653,213행으로 관측되었다. 두 값의 합은 전체 33,696,013행이다. 오프셋은 2025-03-09 03:00:00 `localtime`에서 모든 13개 설비에 대해 바뀐다.
- 이 `+8시간`에서 `+7시간`으로의 변화는 **관측된 변환 패턴**일 뿐이다. 계측기 설정, 원천 시스템의 시간대, DST 적용 여부 또는 변환 이력은 제공되지 않았으므로 원인을 확정하거나 특정 시간대로 자동 보정하지 않는다.
- 경계에서 각 설비의 `localtime`은 02:59:55에서 03:00:00으로 5초 증가하지만, `timestamp`는 10:59:55에서 10:00:00으로 `-3,595,000 ms` 역행한다. 전체 스캔에는 이 rollback이 13건 있다.

### 중복 키의 의미와 처리 정책

인접한 두 행의 `(module(equipment), timestamp)`가 같은 경우는 0건이다. 그러나 이것은 `timestamp` 키가 전체적으로 유일하다는 뜻이 아니다. 5,000 ms 간격에서 `-3,595,000 ms` rollback은 양 끝을 포함해 설비당 `(3,595,000 / 5,000) + 1 = 720`개의 `timestamp` 값을 다시 지나간다. 따라서 커밋된 전체 스캔 요약으로부터 다음 비인접 중복을 추정한다.

| 구분 | 추정값 |
|---|---:|
| 비인접 중복 `(module(equipment), timestamp)` 키 | 9,360개 (720 × 13) |
| 중복 키에 참여하는 행 | 18,720행 |
| 키 유일성 기준 초과 행 | 9,360행 |

이 추정은 원본 CSV를 다시 전역 그룹화한 결과가 아니라, 전체 스캔으로 생성된 5초 간격·rollback·설비 수 요약에서 계산한 값이다. 소비 코드는 다음 규칙을 지켜야 한다.

1. `(module(equipment), timestamp)`를 유일 키로 가정하지 않는다.
2. `drop_duplicates`, SQL `DISTINCT`, 집계 또는 인덱스 변환으로 충돌 행을 조용히 제거하거나 합치지 않는다.
3. 행 식별이 필요하면 원본 행 순서를 보존하고, 현재 달력 분석에는 검증된 `(module(equipment), localtime)` 순서를 사용한다.
4. 중복 해소가 필요한 경우 원본 행을 보존한 채 정책, 충돌 건수, 선택 근거를 산출물 metadata에 기록한다. 시간대·계측기 provenance가 확보되기 전에는 두 행 중 하나를 임의로 정답으로 선택하지 않는다.
5. rollback 경계를 지나는 간격·지속시간은 `timestamp` 차이로 직접 계산하지 않는다. 현재 분석에서는 `localtime`으로 구간을 만들고 경계 품질 플래그를 함께 유지한다.

## 데이터 취급 주의

데이터에는 설비명, 5초 단위 시각, 전력과 에너지 계측값이 포함된다. 외부 공개 또는 제3자 제공 전에는 데이터 소유권, 보안 등급, 익명화 필요성을 별도로 검토해야 한다. 저장소와 향후 Release는 정책상 비공개가 기본안이지만, 현재 원격 저장소는 PUBLIC이고 Release는 미게시 상태다. `SEC-001`·`LEGAL-001`이 해결되기 전에는 원본이나 행 단위 산출물을 Git·Release·외부 서비스에 추가하지 않는다.
