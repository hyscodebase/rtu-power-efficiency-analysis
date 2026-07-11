# 전자책 아카이브

워크스페이스에서 제작한 학습용 전자책의 원고, 그림, 배포본, 검수 기록을 한곳에 보관한다.

## 보유 전자책

| 전자책 | 버전 | 분량 | 상태 | 최종 PDF |
|---|---:|---:|---|---|
| RTU 전력 데이터 분석 A to Z | 1.0 | 118쪽, 32개 장, 실습 10개 | 검수 완료 | [PDF 열기](RTU_Energy_Analytics_A_to_Z/editions/RTU_Energy_Analytics_A_to_Z_KO_v1.0.pdf) |

## 아카이빙 규칙

새 전자책은 `ebook_archive/<book_id>/` 아래에 독립 폴더로 추가한다.

- `editions/`: 독자가 보는 버전별 PDF
- `sources/`: 편집 가능한 원고와 빌드 스크립트
- `figures/`: 본문에 사용한 그래프와 그림
- `fonts/`: 재현 가능한 조판에 필요한 글꼴
- `qa/`: 렌더링·검수 스크립트와 결과
- `manifest.json`: 버전, 분량, 파일 해시, 검수 상태

내용 수정은 원고에서 먼저 하고 PDF 파일명에는 `v<major>.<minor>` 버전을 유지한다. 분석 결론이나 장 구성이 바뀌면 major 버전을, 오탈자와 조판만 고치면 minor 버전을 올린다.
