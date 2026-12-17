# [대시보드 D04] Review days selector · status filter chips

## 카테고리
uiux

## 선정 배경
매수·매도 복기 탭이 고정 7일이라 당일/단기 검증이 불편하고, 판정 상태별 필터가 없다.

## 기대 개선 효과
1/3/7일 전환과 상태 칩으로 복기 대상을 좁혀 사후 검증 루프가 짧아진다.

## 미션
복기 탭에 days=1|3|7 선택과 buy/sell/deferred 상태 필터 칩·필터된 테이블을 구현하라. API days 파라미터 연동.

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
