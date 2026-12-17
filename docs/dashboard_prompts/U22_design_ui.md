# [대시보드 5차 U22] Live-dot pulse on data refresh

## 카테고리
design_ui

## 선정 배경
데이터 갱신 순간이 시각적으로 약해 폴링/SSE 반영이 안 느껴진다.

## 기대 개선 효과
갱신 펄스로 라이브 상태를 체감한다.

## 미션
개요 갱신 시 live-dot 펄 애니메이션을 추가하라.

## 범위
- 대상: `csr6806-ai/stock` 의 FastAPI `dashboard/` 정본 (보조로 `web/` 버전 동기화 가능)
- admin N차 = FastAPI 대시보드 UI/기능 (트레이딩 전략 Drive 프롬프트 아님)

## 완료 기준
- [ ] 동작하는 UI/기능 + 데스크톱·모바일 깨짐 없음
- [ ] 종목코드·시크릿 미노출
- [ ] 테스트 또는 lint 통과
- [ ] changelog 기록 + 커밋/푸시 + PR + CI 그린 후 머지
- [ ] `dashboard/version.py` minor bump + 헤더 v 표기

## 하지 말 것
- 매매 전략·주문 로직 변경
- apple-shop 결제/쇼핑몰 이식
- 무관한 리팩터 대량 수행
