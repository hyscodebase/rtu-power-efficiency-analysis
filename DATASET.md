# RTU Dataset

## 배포 방식

원본 CSV는 4.57GiB로 GitHub 일반 Git의 파일 제한을 넘는다. 저장소 복제 속도와 Git 이력을 보호하기 위해 압축 파일을 `dataset-v1.0` Release asset으로 배포하고, Git에서는 제외한다.

| 항목 | 값 |
|---|---|
| Release tag | `dataset-v1.0` |
| Asset | `rtu_data_full.csv.zip` |
| ZIP 크기 | 1,546,475,080 bytes |
| 압축 해제 크기 | 4,909,245,995 bytes |
| CSV 행 수 | 33,696,013 |
| SHA-256 | `0141f850d2bf5598dbeada91182da66a89729e051f5c869135fa85c87ba042d8` |

비공개 저장소이므로 다운로드하려면 해당 저장소 읽기 권한과 인증된 GitHub CLI가 필요하다.

## 다운로드

자동 다운로드, 해시 검증, 압축 해제를 한 번에 실행한다.

```bash
bash scripts/download_dataset.sh
```

수동으로 받으려면 다음 명령을 사용한다.

```bash
gh release download dataset-v1.0 \
  --repo hyscodebase/rtu-power-efficiency-analysis \
  --pattern 'rtu_data_full.csv.zip'

shasum -a 256 rtu_data_full.csv.zip
unzip -n rtu_data_full.csv.zip rtu_data_full.csv
```

다운로드 후 프로젝트 루트에 `rtu_data_full.csv`가 있어야 Notebook과 `rtu_eda.py`가 기본 설정으로 파일을 찾는다.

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

## 데이터 취급 주의

데이터에는 설비명, 5초 단위 시각, 전력과 에너지 계측값이 포함된다. 외부 공개 또는 제3자 제공 전에는 데이터 소유권, 보안 등급, 익명화 필요성을 별도로 검토해야 한다. 이 저장소와 Release는 기본적으로 비공개로 유지한다.
