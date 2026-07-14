# 변경 이력

## 1.0 재현성·QA 갱신 - 2026-07-14

- 현장 단위가 확인되지 않은 기본 분석을 `unconfirmed/native`로 통일하고, SI 에너지 비교는 확인 모드에서만 수행하도록 원고 수정
- `localtime` 달력축, `timestamp` rollback·중복 보존 정책을 데이터 계약과 일치시킴
- 본문 그림을 최신 정식 분석 산출물 7개와 일대일로 동기화하고 중복 삽입 제거
- 참고문헌 번호와 외부 링크 12개를 보존하도록 HTML 변환기 수정
- Markdown → HTML → PDF → 전 페이지 렌더 → 자동 QA → manifest를 한 명령으로 결속하는 schema v2 빌드 도입
- PDF·HTML 해시, 렌더러 버전, 페이지 PNG fingerprint, contact sheet, 글리프·링크·overflow 검사와 시각 승인 기록 추가
- 5초 유효전력 적분을 `localtime`의 정확한 N-1 인접 구간·좌측 직사각형 방식으로 교정하고 사례 수치 갱신
- 상세 전수 스캔을 typed `rtu_efficiency_scan.py` API/CLI로 추출하고, v9 metadata-last commit과 네 cache CSV의 행 수·byte·SHA-256 검증을 문서화
- cache 이후 점수·요약·검증·11개 CSV export를 import-safe `rtu_efficiency_analysis.py`로 분리하고, scan provenance와 downstream artifact 해시를 `analysis_metadata.json`에 결속
- Notebook 없이 scan/cache부터 검증·11표 export까지 실행하는 기준 CLI와 privacy-safe JSON 요약을 추가하고, `.analysis.lock` 직렬화·stale metadata 제거·metadata-last commit 계약을 문서화
- 공통 `rtu_schema.py` schema v1을 반영해 정확한 19열 ordered header·추가 열 금지, 선두 4,096행 type/calendar preflight, 본 scan 전 청크 wide-parse 검증 후 정규화 및 privacy-safe 오류·bounded probe 한계를 문서화
- 목차 70개 항목에 실제 쪽수를 표시하고, 자리표시자 PDF에서 PDFKit 이동 대상을 추출한 뒤 최종 PDF에서 쪽수·링크 안정성을 다시 검증하는 2단계 빌드 추가
- 표시 수식 24개를 분수·첨자·합/적분 경계를 보존하는 native MathML로 전환하고 원시 `\;` 간격 명령을 QA가 검출하도록 보강
- 수식형 `text` 블록 71개를 밝은 수식 카드와 제어된 줄바꿈으로 개선하고, 장 앞 구분선 때문에 생길 수 있는 고립 빈 페이지를 제거
- 121쪽 전체 자동 QA, contact sheet 7개, 목차·수식·긴 식·기존 빈 페이지 경계의 원본 해상도 시각 검토를 새 PDF/raster fingerprint에 재결속

## 1.0 - 2026-07-11

- 전기 기초부터 현장 검증까지 32개 장 작성
- 대용량 CSV, 시간축, EDA, 전력 KPI, 에너지 적분, 강건 통계 설명 추가
- 실제 RTU 분석 결과와 설비 13·15·17번 사례 수록
- 코드 실습 10개, 데이터 사전, 체크리스트, A-Z 용어집 추가
- 분석 그림 7개와 공식 참고 자료 수록
- A4 PDF 118쪽 생성 및 전 페이지 렌더링 검수 완료
