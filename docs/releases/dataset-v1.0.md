# RTU dataset v1.0

`RTU Power Efficiency Analysis`의 재현용 원본 데이터 압축본이다.

> 상태: 2026-07-14 확인 기준 이 Release는 아직 게시되지 않았다. 이 문서는 사용자 승인 후 비공개 Release를 만들 때 사용할 초안이며, 현재 다운로드 가능하다는 뜻이 아니다.

- Asset: `rtu_data_full.csv.zip`
- 압축 크기: 1,546,475,080 bytes
- 압축 해제 크기: 4,909,245,995 bytes
- 행/열: 33,696,013행, 19열
- 로컬 기간: 2024-12-01 00:00:00 ~ 2025-04-30 00:00:00
- ZIP SHA-256: `0141f850d2bf5598dbeada91182da66a89729e051f5c869135fa85c87ba042d8`
- CSV SHA-256: `3b4e1ff2125ca64612837530a8612fa7f044f398e508e00026097fc788d0dce5`

Release 게시 후 저장소를 clone한 뒤 `bash scripts/download_dataset.sh`를 실행하면 다운로드, ZIP·CSV 무결성 검증, 원자적 압축 해제가 자동으로 진행된다. 기존 CSV도 매번 크기와 SHA-256을 확인하며 손상 파일은 자동 덮어쓰기하지 않는다.

압축본 안의 CSV와 기존 CSV는 `rtu_schema.py` schema v1 preflight도 통과해야 한다. 이 계약은 정확한 19개 컬럼 순서와 선두 4,096행의 논리 타입·14자리 유효 `localtime`을 먼저 검사한다. 이후 본 scan은 모든 청크를 wide dtype으로 읽어 정확한 정수/float32 공통 범위, 유한성, 필드 수와 달력값을 검증한 뒤 분석 dtype으로 정규화한다. schema fingerprint는 `bfbae04acf003693e69b6507ed65e59927ffe8a0e0814b8f29652b1b1c1c61c0`이다.

이 데이터는 설비 운영 텔레메트리이므로 공개 범위와 라이선스가 결정되고 저장소 접근 권한이 있는 사용자만 내려받아야 한다.
