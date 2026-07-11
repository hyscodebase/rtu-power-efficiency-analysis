# RTU 전력 데이터 분석 A to Z

`rtu_data_full.csv`와 `RTU_Power_Efficiency_Analysis.ipynb`를 공부하기 위한 한국어 기술 전자책이다. 전기 비전공자도 따라갈 수 있도록 전압·전류·삼상 전력부터 시작해 대용량 EDA, 전력 KPI, 강건 이상 탐지, 실제 설비 후보 해석, 현장 검증까지 연결했다.

## 바로 보기

- 최종 PDF: [RTU_Energy_Analytics_A_to_Z_KO_v1.0.pdf](editions/RTU_Energy_Analytics_A_to_Z_KO_v1.0.pdf)
- 통합 원고: [RTU_Energy_Analytics_A_to_Z_KO_v1.0.md](sources/RTU_Energy_Analytics_A_to_Z_KO_v1.0.md)
- 빌드용 HTML: [RTU_Energy_Analytics_A_to_Z_KO_v1.0.html](sources/RTU_Energy_Analytics_A_to_Z_KO_v1.0.html)
- 메타데이터 및 해시: [manifest.json](manifest.json)
- 변경 이력: [CHANGELOG.md](CHANGELOG.md)

## 구성

1. 제1부: 전기와 RTU 데이터의 기초
2. 제2부: 대용량 데이터 처리, 품질 검사, 시간축, EDA
3. 제3부: 전력 KPI, 에너지 적분, 물리 일관성, 강건 통계
4. 제4부: 임계값, 상대 초과 소비, 위험 점수, 지속성, 추세
5. 제5부: 3,369만 행 프로젝트 사례와 현장 검증 계획
6. 제6부: 코드가 포함된 실습 워크북 10개
7. 부록: 공식·단위, 19개 컬럼 데이터 사전, 파일 안내, 체크리스트, A-Z 용어집, 공식 참고 자료

최종본은 A4 118쪽이며 32개 장, 실습 10개, 실제 분석 그림 7개를 포함한다. 편집 가능한 원고는 약 9.8만 자다.

## 해석 범위

이 전자책은 전력 소비와 전기 품질의 이상 후보를 찾는 방법을 설명한다. 생산량, 처리량, 양품 수량 같은 산출 변수가 없으므로 설비의 실제 에너지 효율을 확정하지 않는다. `85%`, `210 V`, `198 V`와 복합 위험 점수는 프로젝트의 조사 우선순위용 가설이며 공식 고장 기준이 아니다.

## 재빌드

통합 Markdown과 HTML, 기본 매니페스트를 다시 만들려면 책 폴더에서 다음을 실행한다.

```bash
python3 sources/build_ebook.py
```

HTML을 PDF로 렌더링할 때는 Pretendard 글꼴과 로컬 Chrome을 사용한다. PDF 렌더 후 검수는 다음 순서로 수행한다.

```bash
env CLANG_MODULE_CACHE_PATH=/private/tmp/rtu_swift_clang_cache \
  SWIFT_MODULE_CACHE_PATH=/private/tmp/rtu_swift_module_cache \
  swift qa/render_pdf_pages.swift \
  editions/RTU_Energy_Analytics_A_to_Z_KO_v1.0.pdf \
  /private/tmp/rtu_ebook_pages

python3 qa/audit_render.py \
  /private/tmp/rtu_ebook_pages \
  /private/tmp/rtu_ebook_audit
```

`audit_render.py`는 Pillow가 필요하다. 최종 `qa/render_audit.json`에는 118쪽 전체의 잉크 비율과 콘텐츠 경계 검사가 기록되어 있다.

## 원고 관리

- `front_matter.md`: 들어가는 글, 독자, 학습 목표, 한계
- `part_1_electrical_and_rtu_basics.md`: 제1장~제10장
- `part_2_data_eda_statistics.md`: 제11장~제22장
- `part_3_detection_case_study.md`: 제23장~제32장
- `part_4_workbook_appendices.md`: 실습 10개와 부록
- `build_ebook.py`: 목차, 수식, 표, 코드, 그림을 포함한 통합본 생성기

수정할 때는 분할 원고를 편집하고 `build_ebook.py`를 실행한다. 통합 `.md`와 `.html`은 생성 결과이므로 직접 편집하지 않는다.
