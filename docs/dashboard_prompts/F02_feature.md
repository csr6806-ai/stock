# [대시보드 F02/D12] KPI click → filtered events / review jump

## 카테고리
feature

## 선정 배경
KPI를 보고 관련 이벤트·복기로 가려면 탭을 수동으로 바꿔야 한다.

## 기대 개선 효과
KPI 클릭으로 관련 피드/복기 뷰로 바로 이동해 원인 추적 경로가 단축된다.

## 미션
오늘 매수/매도 KPI→개요+BUY/SELL 필터, 가드 KPI→가드 사유/이벤트, 복기 관련 KPI→복기 탭 점프를 구현하라.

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
