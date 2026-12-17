# [대시보드 2차 F08] Analytics days selector 7/14/30

## 카테고리
feature

## 선정 배경
분석이 30일 고정이라 단기 성과만 보고 싶을 때 불편하다.

## 기대 개선 효과
7/14/30일 전환으로 분석 구간을 바로 좁혀 본다.

## 미션
분석 탭에 days=7|14|30 선택과 /api/analytics?days= 연동을 구현하라.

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
