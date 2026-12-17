# [대시보드 15차 F74] Persist feedLimit already; remember expand preference stub via prefs feedExpanded

## 카테고리
feature

## 선정 배경
피드 펼침 상태가 유지되지 않는다.

## 기대 개선 효과
prefs.feedExpanded로 전체펼침 여부를 기억한다.

## 미션
expand/collapse 시 feedExpanded prefs 저장·부트 복원하라.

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
