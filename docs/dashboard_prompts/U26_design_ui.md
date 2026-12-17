# [대시보드 6차 U26] Header overflow More menu on narrow screens

## 카테고리
design_ui

## 선정 배경
모바일·좁은 화면에서 헤더 버튼이 줄바꿈되며 본문을 밀어낸다.

## 기대 개선 효과
보조 조작을 More 메뉴로 묶어 첫 화면 밀도를 유지한다.

## 미션
좁은 폭에서 URL·테마색·토스트·폴링 버튼을 More 드롭다운으로 접어라.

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
