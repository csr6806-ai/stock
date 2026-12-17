# [대시보드 13차 U63] Scroll-top FAB fade instead of hard hide

## 카테고리
design_ui

## 선정 배경
FAB가 갑자기 사라져 시선이 끊긴다.

## 기대 개선 효과
임계 근처에서 opacity 페이드로 부드럽게 등장·퇴장한다.

## 미션
scrollTopFab에 fade 트랜지션을 적용하라.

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
