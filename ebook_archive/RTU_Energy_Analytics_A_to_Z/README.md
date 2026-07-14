# RTU 전력 데이터 분석 A to Z

`rtu_data_full.csv`와 `RTU_Power_Efficiency_Analysis.ipynb`를 공부하기 위한 한국어 기술 전자책이다. 전기 비전공자도 따라갈 수 있도록 전압·전류·삼상 전력부터 시작해 대용량 EDA, 전력 KPI, 강건 이상 탐지, 실제 설비 후보 해석, 현장 검증까지 연결했다.

## 공개·라이선스 상태

전자책의 공개·복제·수정·재배포 범위는 프로젝트 코드·데이터와 함께 아직 결정되지 않았다. 별도 라이선스가 정해지기 전에는 로컬 검토 자료이며 공개 릴리스나 배포가 승인된 것으로 간주하지 않는다. 조판에 포함된 Pretendard 글꼴에는 별도의 SIL Open Font License 1.1이 적용된다.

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

최종본은 A4 PDF이며 32개 장, 실습 10개, 실제 분석 그림 7개, 실제 이동 대상과 자동 대조한 쪽수 포함 목차를 제공한다. 정확한 쪽수·문자 수·해시는 `manifest.json`에서 확인한다.

## 해석 범위

이 전자책은 전력 소비와 전기 품질의 이상 후보를 찾는 방법을 설명한다. 생산량, 처리량, 양품 수량 같은 산출 변수가 없으므로 설비의 실제 에너지 효율을 확정하지 않는다. `85%`, `210 V`, `198 V`와 복합 위험 점수는 프로젝트의 조사 우선순위용 가설이며 공식 고장 기준이 아니다.

## 재빌드

책 폴더에서 다음 한 명령을 실행하면 분할 원고와 최신 분석 그림을 결속한 뒤 통합 Markdown → 쪽수 자리표시자 HTML/PDF → PDFKit 목차 이동 대상 추출 → 실제 쪽수 HTML/최종 PDF → 목차 이동 대상 재검증 → 전 페이지 렌더 → 자동 QA → contact sheet → manifest 순서로 다시 만든다. 목차 쪽수를 넣은 뒤 페이지가 이동하거나 어느 단계든 실패하면 새 manifest를 승인하지 않는다.

```bash
python3 sources/build_ebook.py
```

현재 산출물의 모든 입력·출력 해시 결속을 다시 검사하려면 다음을 실행한다.

```bash
python3 sources/build_ebook.py --verify
```

PDF 생성에는 Chrome/Chromium, 페이지 렌더와 링크·텍스트 메타데이터에는 macOS Swift/PDFKit, raster 검사와 contact sheet에는 Pillow가 필요하다. Chrome을 자동 탐색하지 못하면 `CHROME_BIN` 또는 `--chrome-bin`으로 실행 파일을 지정한다.

`qa/render_audit.json`은 현재 PDF·HTML SHA-256에 직접 결속된다. 자동 QA는 페이지 연속성·크기, 빈 페이지, 물리적 가장자리/overflow 위험, 추출 글리프, 한글 코드포인트 커버리지, 내부 anchor, 외부 URL과 PDF link annotation, 그림 수를 검사한다. 표시 수식 24개는 native MathML로 조판하고, 수식형 `text` 블록은 별도 가독성 스타일과 제어된 줄바꿈을 사용한다. Chrome의 MathML 근호가 PDFKit 텍스트에 비가시 NUL 구조 구분자를 노출하는 경우는 허용하되, 대체 글리프·그 밖의 제어문자·raster·HTML 원문 검사는 계속 독립적으로 통과해야 한다. 외부 URL의 네트워크 접속 가능 여부는 확인하지 않는다. `qa/contact_sheets/`는 전 페이지 시각 검토용이며, 레이아웃이 바뀐 빌드는 contact sheet를 사람이 다시 확인해야 한다.

모든 contact sheet를 실제로 확인한 뒤에만 현재 raster fingerprint에 시각 승인을 결속한다.

```bash
python3 sources/build_ebook.py --approve-visual-review \
  --reviewer "검토자 이름" \
  --review-notes "전 페이지 contact sheet와 대표 페이지 고해상도 확인"
```

`manifest.json` schema v2는 원고·그림·글꼴·빌드/QA 코드, Markdown·HTML·PDF·QA·contact sheet의 크기와 해시, Chrome/Swift/Python/Pillow 버전, HTML→PDF→QA 관계와 raster fingerprint를 기록한다.

## 원고 관리

- `front_matter.md`: 들어가는 글, 독자, 학습 목표, 한계
- `part_1_electrical_and_rtu_basics.md`: 제1장~제10장
- `part_2_data_eda_statistics.md`: 제11장~제22장
- `part_3_detection_case_study.md`: 제23장~제32장
- `part_4_workbook_appendices.md`: 실습 10개와 부록
- `build_ebook.py`: 2단계 검증형 쪽수 목차, native MathML 수식, 표, 코드, 그림을 포함한 통합본과 PDF/QA/manifest 단일 파이프라인

수정할 때는 분할 원고를 편집하고 `build_ebook.py`를 실행한다. 통합 `.md`·`.html`, PDF, QA JSON, contact sheet, manifest는 생성 결과이므로 직접 편집하지 않는다.
