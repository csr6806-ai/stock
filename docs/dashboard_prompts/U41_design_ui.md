# [대시보드 9차 U41] Mem pill warn tone when RAM low

## 카테고리
design_ui

## 선정 배경
메모리 pill이 항상 동일 톤이라 부족 상황을 놓친다.

## 기대 개선 효과
가용 RAM 낮을 때 경고색으로 즉시 인지한다.

## 미션
mem available이 total의 15% 미만이면 memPill에 경고 톤을 적용하라.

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
