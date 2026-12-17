# [대시보드 9차 F42] Toggle absolute as_of in health strip

## 카테고리
feature

## 선정 배경
health strip 상대시각만 보여 정확한 시각 확인이 번거롭다.

## 기대 개선 효과
클릭으로 상대/절대 as_of를 전환한다.

## 미션
health strip 개요/복기 시각 클릭 시 절대·상대 표시를 토글하라.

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
