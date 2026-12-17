# [대시보드 11차 F55] Analytics reload on accent without full tab reset

## 카테고리
feature

## 선정 배경
액센트 변경 시 차트만 다시 그리면 되는데 탭 상태가 흔들릴 수 있다.

## 기대 개선 효과
액센트 변경 시 analytics 탭이면 차트만 재로드한다.

## 미션
이미 있으면 유지하되 loadAnalytics 호출이 예외 없이 동작하는지 확인하고 canvas 재사용 destroy를 유지하라.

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
