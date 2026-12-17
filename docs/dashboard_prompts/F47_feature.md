# [대시보드 10차 F47] Collapse header secondary on scroll

## 카테고리
feature

## 선정 배경
스크롤 중에도 헤더 보조 버튼이 공간을 쓴다.

## 기대 개선 효과
스크롤 시 More 외 보조 컨트롤을 접어 본문을 확보한다.

## 미션
scrollY>80이면 hdr-more만 남기고 일부 버튼을 숨기는 compact-header 클래스를 토글하라.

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
