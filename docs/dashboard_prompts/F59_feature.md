# [대시보드 12차 F59] Positions CSV includes pnl filter state note

## 카테고리
feature

## 선정 배경
CSV만 보면 어떤 필터였는지 모른다.

## 기대 개선 효과
첫 줄 주석으로 필터 상태를 남긴다.

## 미션
positions CSV 상단에 filter 요약 코멘트 행을 추가하라(종목코드 없이).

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
