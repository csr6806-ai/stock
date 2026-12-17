# [대시보드 4차 U17] Sticky header scroll elevation shadow

## 카테고리
design_ui

## 선정 배경
스크롤 시 sticky 헤더가 본문과 경계가 약해 계층이 흐리다.

## 기대 개선 효과
스크롤 고도 그림자로 헤더 고정감을 강화한다.

## 미션
스크롤 시 sticky 헤더에 elevation shadow 클래스를 토글하라.

## 범위
- 대상: `csr6806-ai/stock` 의 `web/` 대시보드 (필요 시 `dashboard/`·`utils/supabase_sync.py` API 계약만 최소 확장)
- admin N차 = 웹 대시보드 UI/기능 (트레이딩 전략 Drive 프롬프트 아님)

## 완료 기준
- [ ] 동작하는 UI/기능 + 데스크톱·모바일 깨짐 없음
- [ ] 종목코드·시크릿 미노출
- [ ] 테스트 또는 lint 통과
- [ ] changelog 기록 + 커밋/푸시 + PR + CI 그린 후 머지
- [ ] 큐 상태 파일에서 본 항목을 done으로 갱신

## 하지 말 것
- 매매 전략·주문 로직 변경
- apple-shop 결제/쇼핑몰 이식
- 무관한 리팩터 대량 수행
