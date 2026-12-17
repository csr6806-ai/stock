# [대시보드 5차 F25] Poll interval 5 · 15 · 30s when SSE off

## 카테고리
feature

## 선정 배경
SSE off 시 폴링 간격이 고정이라 장중·장후 조절이 안 된다.

## 기대 개선 효과
폴링 간격 선택으로 갱신 빈도를 상황에 맞춘다.

## 미션
SSE off일 때 5/15/30초 폴링 간격 선택과 prefs를 추가하라.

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
